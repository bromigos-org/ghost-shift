#!/usr/bin/env python3
"""The lead: reads what the owner says and, when the control repository's
policy allows, has work started for him. docs/lead.md is the whole picture.

One instance per business, in the lab. It holds no GitHub credential and
executes nothing. What it can do is hand a *start request* to the account
broker's lead port; the fleet's tick (the planner) takes it from there,
decides it by policy.yml, files the issue as the bot and, if policy says so,
starts an agent on it. Everything that guards a start still applies after
that: the planner's start line, the sandbox, the deterministic checks (which
hold a ticket the lead started to the paths and size it declared), the gate
reviewer, the second reviewer on high-risk paths, green checks, the merge
rules.

    POST /v1/intake    Authorization: Bearer <the bridge's token>
                       {"text", "provenance", "channel", "ref", "received_at"}
                       -> {"outcome", "line", "intake_id", "earlier"}
                       or {"reask": ["ticket 7", ...], "provenance", "channel",
                       "ref", "received_at"}: those items' founder
                       questions written again, each comment edited in place
                       (docs/lead.md, "Asking again")
    GET  /healthz      for the kubelet

A message the bridge delivers twice (the same `ref`, its Matrix event id)
within `repeat_window_seconds` is one intake: the second call gets the
first one's answer and starts nothing (its log is read back at start, so a
restart does not forget).

The session store (docs/sessions.md). When `sessions_url` is set, each
finished intake becomes two events for the store, `intake.received` and
`intake.outcome`, in the session of its start request (`lead:<request
id>`) when it has one and in the business's standing VECTOR session
(`assistant:vector`) otherwise. They go to an outbox file beside the log
first and a sender thread posts them, retrying with backoff: the owner's
answer never waits on the store, and the events' keys make a retry safe.

Answers to requests (resolutions.py). When `sessions_url` is set, a
thread also polls the store's answers to requests (`GET /v1/resolutions`,
with the same writer token), copies each one into the log, and, for an
answer that chose an option or an alternative on a request that asked for
follow-up work, leaves a start request with the broker with provenance
`request_answer_owner` or `request_answer_member` and the store's signed
resolution. Its id comes from the answer, so it is never filed twice.

`provenance` is set by the caller's authenticated path: `owner_verified`
only for the owner's own turn in his private chat (the messenger bridge
says so). The lead passes it on; the tick starts nothing alone for any
other value.

One pass per message, deterministic code around two model calls:

  1. two independent readings of the text, by a local model through the
     gateway's chat completions and by a frontier model through its
     Responses API (streamed, list input, the same way scripts/review.py
     asks the gate reviewer; the stream reader is agentlib/responses.py,
     carried in this image). Each answers one strict JSON object: request,
     question, statement or idea; kind; repository; title; paths; size;
     the owner's words that ask for it; the check that says it is done. If
     they differ on intent, kind or repository, the request is `split`,
     and a split request is never started alone. The paths are the ones
     both readings name, and nothing either one alone adds;
  2. for a request, the frontier model writes the brief (goal and the check
     that defines done; what is known; what to read; `Verify:` lines). The
     paths it may touch and its size are written by this code, from 1.;
  3. this code builds the request (the quote must be a literal part of
     the owner's text), leaves it with the broker, and returns one line for
     VECTOR to say. Without a frontier model nothing is sent.

Fail closed: no frontier model, an answer that is not exactly the JSON
asked for, a quote that is not his words, an unknown repository, a broker
that does not take it: nothing is sent, the text is kept, and the line says
so. Credential-shaped strings are redacted before anything is kept, sent to
a model or sent to the broker. A small append-only log (one JSON line per
intake and per outcome) is all it keeps, until the notebook exists.

Standard library only.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import http.client
import json
import os
import queue
import re
import secrets
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

# agentlib/responses.py: beside this file in the image, in scripts/ in the
# repository.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _candidate in (_HERE, os.path.join(os.path.dirname(_HERE), "scripts")):
    if os.path.isfile(os.path.join(_candidate, "agentlib", "responses.py")):
        if _candidate not in sys.path:
            sys.path.insert(0, _candidate)
        break
from agentlib import responses  # noqa: E402
from agentlib import linkpasswords  # noqa: E402  (a password in a link, one rule for every redactor: carried in this image)
from agentlib import decisions  # noqa: E402  (the decision records' routing, ticket 716: beside responses.py in the image)
from agentlib import pipeline  # noqa: E402  (the pipeline's counts, the brief's own reader: carried in this image)
from agentlib import companyrules  # noqa: E402  (the company's rules, docs/company-rules.md: carried in this image)

import trialreading  # noqa: E402  (a second reader not measured yet: beside this file too)
import dayshare  # noqa: E402  (a share a day of a model paid for by the answer: beside this file, here and in the image)
import passtime  # noqa: E402  (beside this file too)
import families  # noqa: E402  (which family a model is of: beside this file, here and in the image)
import resolutions  # noqa: E402  (beside this file, here and in the image)
import storewake  # noqa: E402  (beside this file, here and in the image)
import triaging  # noqa: E402  (beside this file, here and in the image)
import deciding  # noqa: E402  (a ticket beside what the owner decided: beside this file too)
import sizing  # noqa: E402  (the size check: beside this file too)
import facting  # noqa: E402  (what a ticket is worth, read twice: beside this file too)
import generalizing  # noqa: E402  (a held item's public ticket in general words: beside this file too)
import wording  # noqa: E402  (the missing "Done when" lines: beside this file too)
import splitting  # noqa: E402  (the parts of an item that names several repositories: beside this file too)
import keeping  # noqa: E402  (the card keeper: beside this file too)
import ordering  # noqa: E402  (an order about the lead's own rounds: beside this file too)
import asking  # noqa: E402  (the founders' questions about tracker items: beside this file too)
from question_budget import QuestionBudget  # noqa: E402  (one budget per job: beside this file too)
import vectorasks  # noqa: E402  (what VECTOR asked to be looked at now: beside this file too)
import labreading  # noqa: E402  (how the lab is, for a stopped ticket: beside this file too)
import unsticking  # noqa: E402  (the lead's moves on stopped tickets: beside this file too)
import scheduling  # noqa: E402  (jobs through VECTOR, direction, feedback: beside this file too)
import factasking  # noqa: E402  (facts between companies: beside this file too)
import ghostcoord
import goaling  # noqa: E402  (a change to the goals through VECTOR: beside this file too)
import purposing  # noqa: E402  (the purpose lines' words: beside this file too)
import building  # noqa: E402  (VECTOR's builders for the builder lane: beside this file too)
import stewarding  # noqa: E402  (the lines of work's steward: beside this file too)
import learner  # noqa: E402  (learning the owner's answers before answering for him: beside this file too)
import answering  # noqa: E402  (a ghost's question, answered from a basis it can name: beside this file too)
import ghostasks  # noqa: E402  (a ghost's question to work no ghost is on: beside this file too)
import mailing  # noqa: E402  (the mail keeper: beside this file too)
import channelasks  # noqa: E402  (structured proposals and a job's work in a channel: beside this file too)
import workrequest  # noqa: E402  (work from a conversation, BRODEC's Make work: beside this file too)
import ledger as ledger_mod  # noqa: E402  (the commitments ledger: beside this file too)
import handoff  # noqa: E402  (a live ghost session handed to the fleet, HAND TO GHOSTS: beside this file too)
import route as route_mod  # noqa: E402  (which space a turn is for, POST /v1/route: beside this file too)

PROMPTS = os.path.join(_HERE, "prompts")

# The request the bridge sends, and what is checked of it. A work request
# (workrequest.py) carries up to 50 quoted messages beside the owner's words.
MAX_INTAKE_BYTES = 98304
MAX_TEXT_CHARS = 8000
MAX_CONNECTIONS = 16
REQUEST_SECONDS = 5.0
# The lead's results question (`follow_results`): the broker holds it until
# the tick reports an outcome or RESULTS_WAIT_SECONDS pass (its own limit,
# the heartbeat bell's wait); the lead waits that and a margin. Against a
# broker from before the wait, or one that does not answer, it asks every
# RESULTS_PACE_SECONDS as before, and tries the wait again after
# RESULTS_OLD_RECHECK_SECONDS (a new broker image).
RESULTS_WAIT_SECONDS = 240
RESULTS_MARGIN_SECONDS = 15
RESULTS_PACE_SECONDS = 5.0
RESULTS_OLD_RECHECK_SECONDS = 600.0
# A start request (the broker's limits; broker.py parse_lead_request).
MAX_TITLE, MIN_TITLE = 120, 8
MAX_BODY = 8000
MAX_QUOTE = 500
MAX_PATHS = 20
MAX_SIZE = 100000
# What a model may answer, and how long it may take.
MAX_ANSWER_BYTES = 256 * 1024
MAX_STREAM_BYTES = 2 * 1024 * 1024
# The status feed from the broker's mirror (`/v1/lead/feed`): the broker takes
# a feed of up to 4 MiB (its MAX_FEED_BYTES; 1 MiB until 24 Dec 2026) and
# keeps it with `` ` < > & @ `` written as six-byte escapes (broker.py
# `parse_feed`), in an envelope of about 100 bytes. Six times that is room
# for any feed it takes. Until 3 Dec 2026 this read took the default 1 MiB.
MAX_FEED_ANSWER_BYTES = 24 * 1024 * 1024 + 65536
# The steps of what the owner asked for in his chat, posted back in its
# thread (docs/lead.md, "Work from a conversation"): followed this long,
# looked up on the status feed this often, and the last ones kept for the
# bridge's `/v1/updates`.
FOLLOW_SECONDS = 30 * 86400
FEED_FOLLOW_SECONDS = 60.0
# "Filing it within a tick" with nothing to show for it: after this long it is said why it waits, and after the
# second it ends (the broker drops a request no tick decided after a day).
STILL_WAITING_SECONDS = 3600
NO_WORD_SECONDS = 25 * 3600
_DIRECTION_REF_RE = re.compile(r"direction:(dir_[0-9a-hjkmnp-tv-z]{26})")
MAX_UPDATES_KEPT = 500
# The provenance of a founder's own turn in their private chat (the messenger bridge's).
OWNER_PROVENANCE = "owner_verified"
# The recitation's read of the status feed (`Lead.recite`): kept this long, and waited on this long.
RECITE_FEED_SECONDS = 60.0
RECITE_FEED_WAIT = 3.0
# How many asks are tied to their tickets in the session store in one look (a minute).
MAX_NAMED = 100
MAX_UPDATES_SERVED = 50
_MATRIX_EVENT_RE = re.compile(r"\$[!-~]{1,254}")
_MATRIX_ROOM_RE = re.compile(r"![!-~]{1,254}")
# A rule the tick answers an owner's work request with when his asks cannot
# be filed as his here: it is filed as a proposal instead (policy.py check_ticket).
# A message with nothing to start, said.
NOTHING_TO_START = "Noted, nothing to start."
# In front of what came of a message that waited for a plan, said where it was said (`tell_read_again`).
READ_AGAIN = "I've read this again, as I said I would."
# A message read this long after it was written: its readers are told both times (`_late`).
LATE_SECONDS = 3600
REFILE_RULES = ("tracker-items-off", "provenance")
MAX_TAKEN_BACK = 200


def refiled_id(request_id: str) -> str:
    """The id of a refused ask filed again as a proposal: always the same one
    for the same ask, so the broker, which takes an id once, knows a second."""
    return hashlib.sha256(f"refile/{request_id}".encode("ascii")).hexdigest()[:32]


OUTCOMES = ("starting", "proposing", "yours", "noted", "kept", "dropped", "working", "busy", "answered", "coordinated")
# A question about the sales pipeline (docs/lead.md, "The pipeline in a
# founder's chat"): both readings say it is a question, and its words name
# the pipeline. Answered from the broker's counts read, by code.
_PIPELINE_RE = re.compile(r"(?i)\b(pipeline|sales|prospects?|deals?|won|lost)\b")
# What is kept in the log and the session store for such an answer: never the numbers.
PIPELINE_KEPT = "Answered a founder's question about the pipeline from the admin system's counts (said in their chat only)."

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,256}")
_BEARER_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{32,256})")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_KIND_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_PROVENANCE_RE = re.compile(r"[a-z][a-z0-9_]{0,30}")
_CHANNEL_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,30}")
_REF_RE = re.compile(r"[!-~]{1,255}")
_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_PATH_RE = re.compile(r"[A-Za-z0-9._*?/+-]{1,200}")
_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
_MODEL_RE = re.compile(r"[A-Za-z0-9._:/-]{1,80}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_THINKING_RE = re.compile(r"<\s*/?\s*(?:think|thinking|reasoning)\b", re.I)
_FENCE_RE = re.compile(r"\A```(?:json)?[ \t]*\n(.*)\n```\Z", re.S)

# Credential-shaped strings, redacted before anything is kept or sent. The
# shapes the control repository's sanitiser knows (scripts/agentlib/
# sanitizer.py, work.py), copied: of it, this image carries only the rule for links.
_SECRETS = (
    (linkpasswords.RULE, "[REDACTED]"),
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
    """The text with every credential-shaped string replaced."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


def utc(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def one_line(text: str, limit: int) -> str:
    return " ".join(str(text).split())[:limit]


# ------------------------------------------------------------- settings

class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    business: str
    broker_url: str
    gateway_url: str
    local_model: str
    frontier_models: tuple
    start_kinds: tuple
    ask_kinds: tuple
    never_kinds: tuple
    other_kinds: tuple
    max_changed_lines: int
    intake_token_file: str
    broker_token_file: str
    gateway_key_file: str
    log_path: str
    max_log_bytes: int = 50 * 1024 * 1024
    answer_seconds: float = 6.0
    model_seconds: float = 90.0
    queue_size: int = 20
    repeat_window_seconds: int = 86400
    sessions_url: str = ""
    sessions_token_file: str = ""
    outbox_path: str = ""
    max_outbox_bytes: int = 10 * 1024 * 1024
    resolutions_cursor_path: str = ""
    # The purpose lines' words (purposing.py): one local model call when a
    # session's state changes. Off, the store keeps the facts' own words.
    purpose_lines: bool = True
    # The building pass (building.py; docs/lead.md, "Starting builders"): a
    # builder asked of the store for each card on the builder lane. Off, the
    # cards wait for VECTOR or an owner to ask for one.
    builders: bool = True
    # The plan-review trial (sizing.py): a second model reads the
    # size check's splits and high-risk tickets' plans until `trial_until`
    # (a date, UTC), and its verdict is kept beside the plan. '' is off.
    trial_model: str = ""
    trial_until: str = ""
    # Who reviews a big ticket's plan (sizing.py): a gateway model;
    # '' is the trial's model, and with neither the plan goes without a review.
    plan_review_model: str = ""
    # The done contract before planning (sizing.py):
    # on, a big ticket's plan is handed on only with a done contract (each
    # criterion with its check, in ordered milestones). Off until the plan
    # prompt asks for one (the builder's change, CR-74), so plans keep coming.
    done_contract: bool = False
    # The mail keeper (mailing.py; docs/mail.md, "The keeper"): off unless the
    # settings turn it on; a dry run until they say otherwise.
    mail_on: bool = False
    mail_dry_run: bool = True
    mail_drafts: bool = True           # the keeper drafts replies and follow-ups (never on a dry run)
    mail_work: bool = True             # threads a founder marks Ghosts/Work become tracker tickets (never on a dry run)
    # The second reading of a stopped ticket (unsticking.py): a lab model
    # beside `local_model`, so the routine pair spends no paid plan; the
    # frontier is asked only when the two disagree. '' is the older pair (the
    # local model and the frontier). Qwen with its thinking on (the lab repository's
    # LiteLLM `qwen3.8-flash-next`), which every company's lead key allows.
    second_model: str = "qwen3.8-flash-next"
    # How many stopped tickets the lead reads at once (unsticking.py): the lab's
    # model server batches what it is asked at once (2026-12-20: 0 to 1 running,
    # none waiting, while the lead read one ticket at a time, about 65 s each,
    # and the cards on its lane grew). 1 is the old one at a time.
    unstick_at_once: int = 3
    # The questions the lead may ask about one job:
    # one to three; every other open point goes ahead on its stated assumption.
    question_cap: int = 3
    # Routing a turn of the owner's thread to a space (route.py, POST
    # /v1/route; the personal space's lead): None is off, the route 404.
    route: object = None
    # The compiled notebook (compile_notebook.py; docs/lead.md, "The notebook
    # at startup"): loaded and checked once at startup. '' is none.
    notebook_path: str = ""
    # HAND TO GHOSTS (handoff.py): the public keys of the owner's machines whose
    # signed hand-offs this lead files. Empty: every hand-off is refused.
    handoff_keys: tuple = ()
    # Where the facts reading checks the lab model's load (facting.py `busy`): a Prometheus base address and
    # the label selector of the lab model's vLLM. Without it the facts are not read: no reading without a load check.
    facts_load: tuple = ()
    # The lab reads for a stopped ticket (labreading.py; docs/lab-reads.md): None, the default, is off.
    lab_reads: "labreading.LabSettings | None" = None
    # What a model of `frontier_models` may be asked for (`respond`'s purposes), for one that is paid for by the
    # answer; {} is every model for everything. {model: (purpose, ...)}.
    only_for: object = field(default_factory=dict)
    # A share a day, in dollars, of such a model for some of its purposes (dayshare.py `checked`); {} is no share.
    day_share: object = field(default_factory=dict)
    # Those of them whose second reading is not measured yet (trialreading.py): it files proposals, and starts nothing.
    on_trial: tuple = ()
    # The companies whose facts this lead may ask for, {slug: name} (factasking.py; docs/lead-questions.md): {}, the default, asks none.
    lead_questions: dict = field(default_factory=dict)

    @property
    def kinds(self) -> tuple:
        kinds = self.start_kinds + self.ask_kinds + self.never_kinds + self.other_kinds
        return kinds if TICKET_KIND in kinds else kinds + (TICKET_KIND,)


_DEFAULT_KINDS = {
    # The control repository's policy.yml defaults (start_alone, always_ask,
    # never); the tick decides by the file itself. Here they only choose the
    # words of the line VECTOR says, and the vocabulary the readings use.
    "start": ["fix", "test", "docs", "chore", "ci-fix", "research"],
    # `schedule`: add, change, pause or resume a scheduled job (scheduling.py):
    # drafted as a pull request, merged only on the owner's yes.
    "ask": ["feature-large", "deps-major", "release", "migration", "delete", "ops", "goal-change", "message-out", "new-repo", "schedule"],
    "never": ["money", "secret", "sign-in", "live-arm", "other-company", "kill-switch", "policy-change", "budget-change", "outward-switch"],
    "other": ["feature", "deps", "refactor"],
}


def parse_settings(text: str) -> Settings:
    """The settings file: one JSON object, strict. Unknown keys are errors."""
    try:
        data = json.loads(text, object_pairs_hook=_pairs)
    except (ValueError, RecursionError) as error:
        raise SettingsError("the settings are not one JSON object") from error
    if not isinstance(data, dict):
        raise SettingsError("the settings are not one JSON object")
    known = {"business", "broker_url", "gateway_url", "local_model", "frontier_models", "kinds", "max_changed_lines", "intake_token_file",
             "broker_token_file", "gateway_key_file", "log_path", "max_log_bytes", "answer_seconds", "model_seconds", "queue_size",
             "repeat_window_seconds", "sessions_url", "sessions_token_file", "outbox_path", "resolutions_cursor_path", "purpose_lines", "builders",
             "trial_review", "mail", "question_cap", "plan_review_model", "done_contract", "second_model", "route", "notebook_path", "handoff_keys", "facts_load",
             "unstick_at_once", "lab_reads", "only_for", "day_share", "on_trial", "lead_questions"}
    extra = sorted(set(data) - known)
    if extra:
        raise SettingsError(f"unknown key(s) in the settings: {', '.join(extra)}")

    def need(key, regex=None, kind=str):
        value = data.get(key)
        if not isinstance(value, kind) or isinstance(value, bool) or (regex is not None and not regex.fullmatch(value)):
            raise SettingsError(f"`{key}` is missing or has an unexpected shape")
        return value

    def number(key, low, high, default):
        value = data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise SettingsError(f"`{key}` must be a number from {low} to {high}")
        return value

    def path(key):
        value = need(key)
        if not value.startswith("/") or "\x00" in value or len(value) > 500:
            raise SettingsError(f"`{key}` must be an absolute path")
        return value

    models = data.get("frontier_models")
    if not isinstance(models, list) or not 1 <= len(models) <= 5 or not all(isinstance(m, str) and _MODEL_RE.fullmatch(m) for m in models):
        raise SettingsError("`frontier_models` must name one to five models, the first one first")
    only_for = data.get("only_for", {})
    if not isinstance(only_for, dict) or not set(only_for) <= set(models) or len(only_for) >= len(models) or not all(
            isinstance(said, list) and said and all(isinstance(p, str) and p in PURPOSES for p in said) for said in only_for.values()):
        raise SettingsError(f"`only_for` is {{a model of `frontier_models`: a list of {', '.join(PURPOSES)}}}, never for every model, or left out")
    try:
        # What a person asked (`reading`) is never held back by a share.
        day_share = dayshare.checked(data.get("day_share", {}), models, tuple(p for p in PURPOSES if p != "reading"))
    except ValueError as error:
        raise SettingsError(f"`day_share` is not in shape: {error}") from None
    try:
        on_trial = trialreading.checked(data.get("on_trial", []), only_for)
    except ValueError as error:
        raise SettingsError(f"`on_trial` is {error}") from None
    kinds = data.get("kinds", _DEFAULT_KINDS)
    if not isinstance(kinds, dict) or set(kinds) != set(_DEFAULT_KINDS):
        raise SettingsError("`kinds` has exactly: start, ask, never, other")
    lists = {}
    for name in _DEFAULT_KINDS:
        words = kinds[name]
        if not isinstance(words, list) or not all(isinstance(w, str) and _KIND_RE.fullmatch(w) for w in words):
            raise SettingsError(f"`kinds.{name}` must be a list of short words")
        lists[name] = tuple(words)
    sessions_url = data.get("sessions_url", "")
    if sessions_url and (not isinstance(sessions_url, str) or not _URL_RE.fullmatch(sessions_url)):
        raise SettingsError("`sessions_url` must be the session store's address, http(s)://host[:port]")
    if sessions_url and "sessions_token_file" not in data:
        raise SettingsError("`sessions_url` needs `sessions_token_file`")
    log_path = path("log_path")
    if not isinstance(data.get("purpose_lines", True), bool):
        raise SettingsError("`purpose_lines` is true or false")
    if not isinstance(data.get("builders", True), bool):
        raise SettingsError("`builders` is true or false")
    trial = data.get("trial_review", {})
    if (not isinstance(trial, dict) or (trial and set(trial) != {"model", "until"})
            or (trial and (not isinstance(trial["model"], str) or not _MODEL_RE.fullmatch(trial["model"])
                           or not isinstance(trial["until"], str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", trial["until"])))):
        raise SettingsError("`trial_review` is {\"model\": a gateway model, \"until\": \"YYYY-MM-DD\"}, or left out")
    plan_review_model = data.get("plan_review_model", "")
    second_model = data.get("second_model", Settings.second_model)
    if not isinstance(second_model, str) or (second_model and not _MODEL_RE.fullmatch(second_model)):
        raise SettingsError("`second_model` is a gateway model, '' for the frontier, or left out")
    if plan_review_model and (not isinstance(plan_review_model, str) or not _MODEL_RE.fullmatch(plan_review_model)):
        raise SettingsError("`plan_review_model` is a gateway model, or left out")
    if not isinstance(data.get("done_contract", False), bool):
        raise SettingsError("`done_contract` is true or false, or left out")
    if data.get("done_contract", False) and not (plan_review_model or trial.get("model")):
        # A contract no reviewer read is never handed on (sizing.py `plan`).
        raise SettingsError("`done_contract` needs a plan reviewer: `plan_review_model` or `trial_review`")
    mail = data.get("mail", {})
    if not isinstance(mail, dict) or set(mail) - {"on", "dry_run", "drafts", "work"} or not all(isinstance(v, bool) for v in mail.values()):
        raise SettingsError("`mail` is {\"on\": true|false, \"dry_run\": true|false, \"drafts\": true|false, \"work\": true|false}, or left out")
    load = data.get("facts_load", {})
    if (not isinstance(load, dict) or set(load) - {"prometheus", "selector"} or ("prometheus" in load and not (isinstance(load["prometheus"], str)
            and _URL_RE.fullmatch(load["prometheus"].rstrip("/")))) or not isinstance(load.get("selector", ""), str)
            or not re.fullmatch(r'(\{[A-Za-z_]+="[A-Za-z0-9._/-]{1,80}"(,[A-Za-z_]+="[A-Za-z0-9._/-]{1,80}"){0,3}\})?', load.get("selector", ""))):
        raise SettingsError('`facts_load` is {"prometheus": "<address>", "selector": "{namespace=\\"...\\"}"}, or left out')
    route = None
    if "route" in data:
        try:
            route = route_mod.parse_config(data["route"])
        except route_mod.ConfigError as error:
            raise SettingsError(str(error)) from None
    try:
        lab_reads = labreading.parse(data.get("lab_reads"))
    except labreading.LabSettingsError as error:
        raise SettingsError(str(error)) from None
    try:
        lead_questions = factasking.parse(data.get("lead_questions"))
    except ValueError as error:
        raise SettingsError(str(error)) from None
    handoff_keys = data.get("handoff_keys", [])
    if not handoff.keys_ok(handoff_keys):
        raise SettingsError(f"`handoff_keys` is a list of at most {handoff.MAX_KEYS} machine keys, each \"ed25519:<32 bytes in base64>\", or left out")
    every = [w for name in _DEFAULT_KINDS for w in lists[name]]
    if len(set(every)) != len(every) or not lists["start"]:
        raise SettingsError("a kind may be in one list only, and `kinds.start` names at least one")
    return Settings(
        business=need("business", _NAME_RE), broker_url=need("broker_url", _URL_RE).rstrip("/"), gateway_url=need("gateway_url", _URL_RE).rstrip("/"),
        local_model=need("local_model", _MODEL_RE), frontier_models=tuple(models), start_kinds=lists["start"], ask_kinds=lists["ask"],
        never_kinds=lists["never"], other_kinds=lists["other"], max_changed_lines=int(number("max_changed_lines", 1, MAX_SIZE, 400)),
        intake_token_file=path("intake_token_file"), broker_token_file=path("broker_token_file"), gateway_key_file=path("gateway_key_file"),
        log_path=log_path, max_log_bytes=int(number("max_log_bytes", 1024 * 1024, 10 * 1024 ** 3, 50 * 1024 * 1024)),
        answer_seconds=float(number("answer_seconds", 0.5, 7.5, 6.0)), model_seconds=float(number("model_seconds", 5, 600, 90.0)),
        queue_size=int(number("queue_size", 1, 200, 20)), repeat_window_seconds=int(number("repeat_window_seconds", 60, 30 * 86400, 86400)),
        sessions_url=sessions_url.rstrip("/"), sessions_token_file=path("sessions_token_file") if "sessions_token_file" in data else "",
        outbox_path=path("outbox_path") if "outbox_path" in data else os.path.join(os.path.dirname(log_path), "sessions-outbox.jsonl"),
        resolutions_cursor_path=(path("resolutions_cursor_path") if "resolutions_cursor_path" in data
                                 else os.path.join(os.path.dirname(log_path), "resolutions-cursor.json")),
        purpose_lines=data.get("purpose_lines", True), builders=data.get("builders", True), trial_model=trial.get("model", ""), trial_until=trial.get("until", ""),
        plan_review_model=plan_review_model, done_contract=data.get("done_contract", False), second_model=second_model,
        unstick_at_once=int(number("unstick_at_once", 1, 6, 3)),
        mail_on=mail.get("on", False), mail_dry_run=mail.get("dry_run", True), mail_drafts=mail.get("drafts", True),
        mail_work=mail.get("work", True), question_cap=_question_cap(data.get("question_cap", 3)), route=route,
        notebook_path=path("notebook_path") if "notebook_path" in data else "", handoff_keys=tuple(handoff_keys),
        lab_reads=lab_reads,
        lead_questions=lead_questions,
        facts_load=(load["prometheus"].rstrip("/"), load.get("selector", "")) if load.get("prometheus") else (),
        only_for={model: tuple(said) for model, said in only_for.items()}, day_share=day_share, on_trial=on_trial,
    )


def _question_cap(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 3:
        raise SettingsError("`question_cap` must be a whole number from 1 to 3")
    return value


def read_secret(path: str, shape=_TOKEN_RE) -> str:
    """A secret from its mounted file, read when it is needed (a rotated file
    is used on the next request). '' when it is missing or not a secret."""
    try:
        with open(path, "rb") as handle:
            value = handle.read(4097).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return value if len(value) <= 4096 and shape.fullmatch(value) else ""


# ------------------------------------------------------------------ JSON

def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _no_constant(_name):
    raise ValueError("not a JSON number")


def strict_object(answer: str, keys: set, optional: frozenset = frozenset()) -> dict | None:
    """A model's answer as exactly one JSON object with exactly these keys,
    optionally in one code fence, or None. A key twice, a thinking tag
    anywhere, text around the object: None. Nothing is searched for inside
    an answer and nothing is stripped from it but the one fence. Keys in
    `optional` may all be left out (an answer in the shape from before they
    were asked for), never some of them."""
    if not isinstance(answer, str) or _THINKING_RE.search(answer):
        return None
    text = answer.strip()
    fenced = _FENCE_RE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        data = json.loads(text, object_pairs_hook=_pairs, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or (set(data) != keys and not (optional and set(data) == keys - optional)):
        return None
    return data


READING_KEYS = {"intent", "kind", "repo", "title", "paths", "size", "quote", "done", "assignee"}
# A request's open points: where plausible readings
# of the owner's goal lead to different actions and the step is costly or
# hard to undo, each with the assumption the lead goes ahead on. A reading
# from before them (no `open`) has none.
MAX_OPEN = 5
MAX_OPEN_QUESTION = 100
MAX_OPEN_ASSUMPTION = 80
_OPEN_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,39}")
# How long a question the lead asked is not asked again about the same work
# (the owner has it; his next message is its answer): its assumption is said instead.
ASKED_SECONDS = 7 * 86400
_ASK_KEY_RE = re.compile(r"[0-9a-f]{12}:[a-z][a-z0-9-]{0,39}")
# "File a ticket for X, assign it to Y" (docs/lead.md, "Tickets"): an item
# in the company's tracker, filed by the tick, never a start.
TICKET_KIND = "ticket"
# What a request says of its readings (docs/lead.md, "One reading is not
# two"): `agreed` (two readings of different families said the same),
# `split` (they did not, or the local one could not be had), `one-reading`
# (the frontier's answer came from the local model or its family, so there
# was only one). Every reader acts on `agreed` alone, by equality: any other
# value, known or not, is never agreement.
AGREED, SPLIT, ONE_READING = "agreed", "split", "one-reading"
# What `Gateway.chat_answered` gives for a model name a reply gave that cannot be kept: of no family (families.py).
UNREADABLE_MODEL = "?"
_NO_MODEL_FIELD = object()
AGREEMENTS = (AGREED, SPLIT, ONE_READING)
# Work that goes ahead on one reading, filed as a proposal that says so
# (never started alone): the kinds the reading vocabulary has for something
# broken now. `ci-fix` is a red check on a default branch (docs/tickets.md);
# the others only where a business's `kinds` name them. Anything else waits
# for a plan.
URGENT_KINDS = ("ci-fix", "incident", "main-broken", "hotfix")
# When no plan says when it resets (the frontier failed for another reason,
# or the gateway put another model in), one reading is read again after this.
PLAN_RETRY_SECONDS = 1800
# What `only_for` may name: the purposes `Gateway.respond` is asked with that a setting may single out.
PURPOSES = ("triage", "plan", "size", "unstick", "reading", "order", "goals", "schedule")
# How often a plan that named a later reset is asked anyway (`Gateway.look_again`): as often as one that named none.
PLAN_LOOK_SECONDS = 1800
# A plan that came back while a pass was reading: read again after this.
PLAN_RECHECK_SECONDS = 60
# A message waits for a plan at most this long; then it counts as unanswered and the asker is
# told so (`plan_wait_over`), never dropped unsaid. No cap on how many wait at once.
PLAN_WAIT_MAX_SECONDS = 7 * 86400
_ASSIGNEE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
# How alike the two readings' titles of a ticket must be: the share of
# words they have in common (of all the words either has).
TITLE_AGREEMENT = 0.5
INTENTS = ("request", "question", "statement", "idea", "order")
BRIEF_KEYS = {"goal", "done", "known", "read", "verify"}
_CITATION_LABEL = re.compile(r"\b(?:memory\s+record\s+[\w-]+(?:\s+\([\w-]+\))?|(?:applicable\s+)?owner\s+preference)\s*:", re.I)
# Skip citations that filing the ticket would rewrite (agentlib/leadtickets.py _plain) or that hide text.
_ISSUE_MARKUP = re.compile(r"@|<|::|agent-may-edit:|!\[|\]\(|\b(?:clos(?:e[sd]?|ing)|fix(?:e[sd]?|ing)?|resolv(?:e[sd]?|ing))\b"
                           r"\s*:?\s*(?:#\d|[\w.-]+/[\w.-]+#\d|GH-\d|https?://)", re.I)


def path_ok(path) -> bool:
    if not isinstance(path, str) or not _PATH_RE.fullmatch(path):
        return False
    parts = path.split("/")
    return not path.startswith("/") and ".." not in parts and "" not in parts


def concrete(path: str) -> bool:
    return any(part and "*" not in part and "?" not in part for part in path.split("/"))


def text_ok(value, high: int, low: int = 0) -> bool:
    return isinstance(value, str) and low <= len(value) <= high and not _CONTROL_RE.search(value)


def parse_reading(answer: str, kinds: tuple, repos: tuple) -> dict | None:
    """One reading, checked field by field; None if it is not one."""
    # `assignee` and `open` may each be left out (a reading in a shape from before either).
    data = (strict_object(answer, READING_KEYS | {"open"}, frozenset({"assignee", "open"})) or strict_object(answer, READING_KEYS, frozenset({"assignee"}))
            or strict_object(answer, (READING_KEYS - {"assignee"}) | {"open"}))
    if data is None or data["intent"] not in INTENTS:
        return None
    size = data["size"]
    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_SIZE or not isinstance(data["paths"], list):
        return None
    if data["intent"] != "request":
        return {"intent": data["intent"], "kind": None, "repo": None, "title": None, "paths": [], "size": 0, "quote": None, "done": None, "assignee": None,
                "open": []}
    assignee = data.get("assignee")
    if assignee is not None and (not isinstance(assignee, str) or not _ASSIGNEE_RE.fullmatch(assignee.strip())):
        return None
    kind, repo = data["kind"], data["repo"]
    if not isinstance(kind, str) or kind not in kinds:
        return None
    if repo is not None and (not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or repo in (".", "..")):
        return None
    if repos and repo not in repos:
        repo = None  # not one of the names it was given: no repository
    if not text_ok(data["title"], 200, 1) or "\n" in data["title"] or not all(isinstance(p, str) for p in data["paths"]):
        return None
    for key, limit in (("quote", MAX_QUOTE), ("done", 300)):
        # A long quote or check is cut to its limit, never the reading lost:
        # a quote's beginning is still his words (2026-12-11, a proposal
        # whose "Done when" ran past 300 characters was "not read clearly").
        if data[key] is not None and not text_ok(data[key], 100000, 1):
            return None
        if data[key] is not None:
            data[key] = data[key][:limit]
    paths = list(dict.fromkeys(p for p in data["paths"] if path_ok(p)))[:MAX_PATHS]
    if kind == TICKET_KIND:
        # A tracker item touches no repository and no path.
        repo, paths, size = None, [], 0
    return {"intent": "request", "kind": kind, "repo": repo, "title": data["title"], "paths": paths, "size": size, "quote": data["quote"],
            "done": data["done"], "assignee": assignee.strip() if kind == TICKET_KIND and assignee else None, "open": open_points(data.get("open"))}


def open_points(found) -> list:
    """A reading's `open`, held to its shape: at most MAX_OPEN points
    {id, question, assumption}, each id once. A point that is not one is
    dropped, never the reading: the work goes ahead without it."""
    out, ids = [], set()
    for point in found if isinstance(found, list) else []:
        if not isinstance(point, dict) or set(point) != {"id", "question", "assumption"}:
            continue
        ident, question, assumption = point["id"], point["question"], point["assumption"]
        if not isinstance(ident, str) or not _OPEN_ID_RE.fullmatch(ident) or ident in ids:
            continue
        if not text_ok(question, 300, 8) or not text_ok(assumption, 300, 3):
            continue
        question = one_line(redact(question), MAX_OPEN_QUESTION).rstrip()
        if not question.endswith("?"):
            continue
        ids.add(ident)
        out.append({"id": ident, "question": question, "assumption": one_line(redact(assumption), MAX_OPEN_ASSUMPTION).rstrip(" .")})
        if len(out) >= MAX_OPEN:
            break
    return out


def ask_within(line: str, points: list, asked: list, limit: int = 600) -> str:
    """The answer's line with what the lead assumed and what it asks
   : every open point's assumption, then the questions the
    job's budget took, numbered, and the points it did not ask. Fits
    `limit` (the store's): the questions are kept whole, the assumptions
    are shortened first."""
    if not points:
        return line
    chosen = [p for p in points if p["id"] in asked]
    others = [p for p in points if p["id"] not in asked]
    questions = (" Asking: " + " ".join(f"({n}) {p['question']}" for n, p in enumerate(chosen, 1))) if chosen else ""
    skipped = (f" Not asked: {len(others)} more point(s), past this job's question budget or asked before; I went with the assumption.") if others else ""
    room = limit - len(line) - len(questions) - len(skipped) - len(" Assuming: .")
    said = []
    for point in points:
        piece = point["assumption"]
        if len("; ".join(said + [piece])) > room:
            left = room - len("; ".join(said)) - (2 if said else 0)
            if left >= 20:
                said.append(piece[:left - 1].rstrip() + "…")
            break
        said.append(piece)
    assuming = f" Assuming: {'; '.join(said)}." if said else ""
    return one_line(line + assuming + questions + skipped, limit)


def _words(title: str) -> set:
    return set(re.findall(r"[a-z0-9]+", (title or "").casefold()))


def titles_agree(one: str, other: str) -> bool:
    """Do two readings' titles of a ticket say the same thing? The same
    words, mostly: at least TITLE_AGREEMENT of all the words either has are
    in both, or one's words are all in the other's. Deterministic, so a
    reading that drifts to another task is a split."""
    a, b = _words(one), _words(other)
    if not a or not b:
        return False
    return a <= b or b <= a or len(a & b) / len(a | b) >= TITLE_AGREEMENT


def ticket_question(local: dict, frontier: dict) -> str:
    """The two readings of a ticket that differ, as the question that
    settles them: the titles and owners each reading gave, as options."""
    asks = []
    if not titles_agree(local["title"], frontier["title"]):
        asks.append(f"Which title: (1) \"{one_line(redact(frontier['title']), 100)}\" or (2) \"{one_line(redact(local['title']), 100)}\"?")
    whose = {(r["assignee"] or "nobody yet").casefold(): r["assignee"] or "nobody yet" for r in (local, frontier)}
    if len(whose) > 1:
        asks.append(f"Whose is it: {' or '.join(whose.values())}?")
    return "I kept that, but nothing is filed yet: I read the ticket two ways. " + " ".join(asks)


def parse_brief(answer: str) -> dict | None:
    data = strict_object(answer, BRIEF_KEYS)
    if data is None:
        return None
    if not (text_ok(data["goal"], 1200, 1) and text_ok(data["done"], 300, 1) and text_ok(data["known"], 1200)):
        return None
    read, verify = data["read"], data["verify"]
    if not isinstance(read, list) or len(read) > 10 or not all(path_ok(p) for p in read):
        return None
    if not isinstance(verify, list) or not 1 <= len(verify) <= 5 or not all(text_ok(v, 300, 1) and "\n" not in v for v in verify):
        return None
    if any(_CITATION_LABEL.search(value) for value in (data["goal"], data["done"], data["known"], *verify)):
        return None
    return data


# --------------------------------------------------------------- gateway

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _open(request, timeout: float):
    """No proxy from the environment and no redirects: a key goes to the
    address it was meant for and nowhere else."""
    return urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({})).open(request, timeout=timeout)


class Gateway:
    """The model gateway: the local model by chat completions, the frontier
    model by the Responses API. Every failure is None: the caller decides
    what that means (for the frontier model: nothing is sent)."""

    def __init__(self, settings: Settings, opener=_open, clock=time.monotonic, log: Log | None = None, spent: "responses.SpentRoutes | None" = None,
                 sleep=time.sleep):
        self.settings, self.opener, self.clock, self.sleep = settings, opener, clock, sleep
        self.log = log
        self.answers = 0                # models' answers so far, whoever asked: are the models there at all?
        # Why this thread's last `chat` answered nothing (`chat_failure`): "" when it answered, else
        # "capacity" (429, 5xx, no connection), "late" (its time was up) or "answer" (refused shape, cut short, unreadable).
        self._why = threading.local()
        # The routes whose plan said "usage limit", until each resets: kept
        # beside the log, so a restart does not ask a spent plan again.
        self.spent = spent if spent is not None else responses.SpentRoutes(
            os.path.join(os.path.dirname(settings.log_path), "spent-routes.json") if settings.log_path else "")
        self._looked: dict = {}         # when each of them was last asked anyway (`look_again`)
        # What is left today of a model paid for by the answer (dayshare.py), kept beside the log too.
        self.share = dayshare.DayShare(getattr(settings, "day_share", {}), os.path.join(os.path.dirname(settings.log_path), "day-share.json")
                                       if settings.log_path else "", self.spent.clock)
        # The compiled notebook's block (notebook_block), set by the Lead once
        # it loaded one: put before the instructions of every frontier request
        # (`respond`), never the local model's short turns (`chat`) or a trial.
        self.notebook_block, self.notebook_version, self._notebook_said = "", "", False
        # Which model answered this thread's last `respond`, as the gateway's
        # reply names it (`answered`): ('', '') until one answered.
        self._answered = threading.local()

    def use_notebook(self, notebook: str, version: str) -> None:
        self.notebook_block, self.notebook_version = notebook_block(notebook, version), version

    def _key(self) -> str:
        return read_secret(self.settings.gateway_key_file, re.compile(r"[!-~]{8,4096}"))

    def chat(self, model: str, system: str, user: str, max_tokens: int = 1200, caller: str = "lead", tags: tuple = (),
             seconds: float | None = None, thinking: int = 0, shape: dict | None = None) -> str | None:
        """`caller` goes as the request's `user`, so the gateway counts each
        reading by who asked (its end_user label). The gateway keeps no prompt
        (litellm_settings.turn_off_message_logging), so nothing is lost by
        letting it count: until 2026-12-17 every call sent "no-log", which
        also kept it out of every counter, and three in four of the lab
        model's requests had no name. `tags`: the gateway's `metadata.tags`.
        `seconds`: how long this call may take, `model_seconds` when not given.
        `thinking`: the most tokens a thinking model may think, inside
        `max_tokens`: there vLLM ends the thinking and the answer follows.
        0 sends no such bound. `shape`: the JSON schema the answer must
        have, which the model server holds it to."""
        self._why.reason = "answer"
        self._why.model = ""
        key = self._key()
        if not key:
            return None
        body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0,
                "max_tokens": int(max_tokens), "stream": False, "user": caller,
                **({"metadata": {"tags": list(tags)}} if tags else {}), **({"thinking_token_budget": int(thinking)} if thinking else {}),
                **({"response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": shape, "strict": True}}} if shape else {})}
        request = urllib.request.Request(f"{self.settings.gateway_url}/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with self.opener(request, self.settings.model_seconds if seconds is None else float(seconds)) as response:
                if response.status != 200:
                    self._why.reason = "capacity" if response.status == 429 or response.status >= 500 else "answer"
                    return None
                raw = response.read(MAX_ANSWER_BYTES + 1)
            if len(raw) > MAX_ANSWER_BYTES:
                return None
            data = json.loads(raw.decode("utf-8"))
            choice = data["choices"][0]
            text = choice["message"]["content"]
            # _NO_MODEL_FIELD: the reply has no model field at all; a field that is there but null, false or empty is a name not kept.
            reported = data["model"] if "model" in data else _NO_MODEL_FIELD
        except urllib.error.HTTPError as error:
            error.close()
            self._why.reason = "capacity" if error.code == 429 or error.code >= 500 else "answer"
            return None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            self._why.reason = "late" if isinstance(error, TimeoutError) else "capacity"       # a connection not made in time is a URLError
            return None
        except (ValueError, KeyError, IndexError, TypeError):
            return None
        if choice.get("finish_reason") == "length":
            self._why.reason = "length"      # cut short at max_tokens, also in its thinking with no answer begun: the model's, like any answer
            return None
        if not isinstance(text, str) or choice.get("finish_reason") != "stop" or key in text:
            return None
        self._why.reason = ""
        self.answers += 1
        # Which model answered, as the reply names it (`chat_answered`): the gateway can put another one in. A name
        # it gave that cannot be kept is UNREADABLE_MODEL, never '' (which means it gave none).
        if reported is _NO_MODEL_FIELD:
            self._why.model = ""
        else:
            self._why.model = reported if (isinstance(reported, str) and _MODEL_RE.fullmatch(reported) and redact(reported) == reported
                                           and key not in reported) else UNREADABLE_MODEL
        return text

    def chat_answered(self) -> str:
        """The model this thread's last `chat` answer names: '' when it named
        none, UNREADABLE_MODEL when the name could not be kept (of no family)."""
        return getattr(self._why, "model", "")

    def chat_failure(self) -> str:
        """Why this thread's last `chat` answered nothing: '' (it answered),
        'capacity' (the gateway or model server could not take it: 429, 5xx,
        no connection), 'late' (it was still answering when this call's time
        was up), 'length' (cut short at max_tokens) or 'answer' (refused or
        unreadable): the last two the model's, not the server's."""
        return getattr(self._why, "reason", "")

    def respond(self, instructions: str, user: str, *, intake_id: str = "", purpose: str = "", others: bool = False, past_share: bool = False) -> str | None:
        """The frontier model's answer: the first model, and a later one
        only when the gateway says the one before cannot serve (HTTP 429 or
        5xx twice, no connection twice, or a 400/404 that names the model).
        Never after a model answered: a broken answer is the result.
        `others`: only models of another family than the local one are asked,
        for an answer that counts for nothing when it is the local family's.
        `past_share`: the last reading of something begun, which a day's share
        (dayshare.py) no longer holds back: the share decides what is begun."""
        self._answered.value, self._answered.skipped, self._answered.broke = ("", ""), [], []
        key = self._key()
        if not key:
            return None
        instructions = self._with_notebook(instructions, purpose)
        give_up = self.clock() + self.settings.model_seconds
        call_id = secrets.token_hex(16)
        for model in self._other_family(purpose) if others else self.settings.frontier_models:
            if purpose not in self.settings.only_for.get(model, (purpose,)):
                continue        # paid by the answer, and not for this
            if self.spent.spent(model) is not None:
                # Its plan said "usage limit": skipped until its reset, so the
                # call goes straight to the next route (2026-12-09).
                self._receipt(call_id, intake_id, purpose, model, "skipped_spent", "")
                self._answered.skipped.append(model)
                continue
            if not past_share and self.share.held_until(model, purpose) is not None:
                self._receipt(call_id, intake_id, purpose, model, "skipped_share", "")
                continue
            marked = self.spent.until.get(model)
            self._why.usage, thinking = None, self.share.thinking(model, purpose)
            status, text, response_model = self._respond_one(model, instructions, user, key, give_up, **({"thinking": thinking} if thinking else {}))
            dollars = self.share.charge(model, purpose, self._why.usage)
            self._receipt(call_id, intake_id, purpose, model, status, response_model, dollars)
            if status == "unavailable" and self.spent.until.get(model) != marked:
                # Its plan said "usage limit" just now: passed over as spent too (`skipped_spent`).
                self._answered.skipped.append(model)
            elif text is None:
                self._answered.broke.append(model)
            if status != "unavailable":
                if text is not None:
                    self._answered.value = (model, response_model)
                return text
        return None

    def _other_family(self, purpose: str) -> list:
        """The frontier models for this purpose of another family than the local model's, none of them on trial: what one of
        those reads alone still waits for these."""
        local = families.family(self.settings.local_model)
        return [model for model in self.settings.frontier_models
                if purpose in self.settings.only_for.get(model, (purpose,)) and families.family(model) != local
                and model not in self.settings.on_trial]

    def _held_until(self, model: str, purpose: str | None) -> float | None:
        """When this model can be asked for the purpose again (unix seconds): its plan's reset or its day's share, the
        later of the two; None when it can be asked now."""
        waits = [at for at in (self.spent.spent(model), self.share.held_until(model, purpose)) if at is not None]
        return max(waits) if waits else None

    def other_family_has_room(self, purpose: str) -> bool:
        """Is there a model of another family than the local one's to ask for
        this purpose, its plan not known to be used up and its share of the
        day not either?"""
        return any(self._held_until(model, purpose) is None for model in self._other_family(purpose))

    def next_is_paid(self, purpose: str) -> bool:
        """Is the model `respond` would ask first now one that is paid for by the answer (the settings' `only_for` or `day_share`
        name it)?"""
        first = next((m for m in self.settings.frontier_models if purpose in self.settings.only_for.get(m, (purpose,)) and self._held_until(m, purpose) is None), "")
        return first in self.share.shares or first in self.settings.only_for

    def wait_why(self, purpose: str) -> str:
        """Why no model of another family can be asked for this now, for the log: `day_share` when one's plan has room
        and only its day's share holds it back, else `plans_used_up`."""
        return "day_share" if any(self.spent.spent(m) is None and self.share.held_until(m, purpose) is not None
                                  for m in self._other_family(purpose)) else "plans_used_up"

    def _with_notebook(self, instructions: str, purpose: str) -> str:
        """The same block first on every request, so the gateway's prompt
        cache keeps it; the version is said once, at the first request."""
        if self.notebook_block and not self._notebook_said and self.log is not None:
            self._notebook_said = True
            self.log.say(event="notebook_used", version=self.notebook_version, purpose=purpose or "judgement")
        return (self.notebook_block or "") + instructions

    def respond_as(self, model: str, instructions: str, user: str, *, purpose: str = "") -> tuple[str | None, str]:
        """(one named model's answer, the model the gateway's reply says gave
        it), with no fallback: for an answer that counts only when it is
        that model's (`answered_by_model`). (None, '') when it did not answer."""
        key = self._key()
        if not key:
            return None, ""
        call_id = secrets.token_hex(16)
        if self.spent.spent(model) is not None:
            self._receipt(call_id, "", purpose, model, "skipped_spent", "")
            return None, ""
        status, text, response_model = self._respond_one(model, self._with_notebook(instructions, purpose), user, key,
                                                         self.clock() + self.settings.model_seconds)
        self._receipt(call_id, "", purpose, model, status, response_model)
        return (text, response_model) if status == "ok" else (None, "")

    def answered(self) -> tuple:
        """(the route asked, the model the gateway's reply names) of this
        thread's last `respond` that answered; ('', '') when it did not. The
        reply's name is '' when it named none or an unreadable one."""
        return getattr(self._answered, "value", ("", ""))

    def second_reading(self, local_model: str | None = None) -> bool:
        """Whether this thread's last `respond` answer is a reading
        independent of the local model's (families.py): the model the
        gateway's reply names, never the route asked for, since the gateway
        can serve another. A reply that names none, the local model or its
        family is one reading, not two. `local_model`: the model the local
        reading's reply named (`chat_answered`), else the one the settings name."""
        return families.second_reading(local_model or self.settings.local_model, self.answered()[1])

    def skipped_spent(self) -> list:
        """The routes this thread's last `respond` passed over as spent: so
        marked before it, or whose plan said "usage limit" during it."""
        return list(getattr(self._answered, "skipped", []))

    def broke(self) -> bool:
        """Did a route of another family than the local model's fail this
        thread's last `respond` though its plan is not spent (no answer, a
        cut-off one, no connection)? Then it can be asked again at once, and
        nothing waits for a plan because of it."""
        local = families.family(self.settings.local_model)
        return any(families.family(model) != local for model in getattr(self._answered, "broke", []))

    def plan_back(self, purpose: str | None = None) -> float | None:
        """When a frontier route of another family than the local model's is
        back (unix seconds): the soonest reset of those whose plan said
        "usage limit" (`spent`). None when none of them is spent: then what
        failed was not a plan's limit, and no reset is known. With `purpose`,
        only of the routes that may be asked for it, their day's share counted."""
        local = families.family(self.settings.local_model)
        resets = ([self.spent.spent(model) for model in self.settings.frontier_models if families.family(model) != local] if purpose is None
                  else [self._held_until(model, purpose) for model in self._other_family(purpose)])
        resets = [at for at in resets if at is not None]
        return min(resets) if resets else None

    def plan_wait(self, others: tuple = (), purpose: str | None = None) -> float | None:
        """For work whose second reading could not be had: the seconds until
        it is read again when that is because the plans are used up (the
        soonest reset, PLAN_RETRY_SECONDS at most), else None. `others`:
        routes asked beside the chain (the plan's reviewer). `purpose`: as in `plan_back`."""
        resets = [at for at in (self.plan_back(purpose), *(self.spent.spent(model) for model in others)) if at is not None]
        if not resets:
            return PLAN_RECHECK_SECONDS if self.skipped_spent() else None
        return min(PLAN_RETRY_SECONDS, max(PLAN_RECHECK_SECONDS, min(resets) - self.spent.clock()))

    def look_again(self) -> list:
        """Is a plan back before the reset it named? One tiny request each
        PLAN_LOOK_SECONDS to each used-up plan of the chain; the first
        answer ends its wait (`spent`), a refusal changes nothing. On
        2026-12-25 the ChatGPT plan was back 23 hours before the time it had
        named, and the Lead asked it nothing: about 200 cards waited for the
        paid model's few cents a day. A model paid for by the answer is not
        looked at, nor is a plan asked again within PLAN_LOOK_SECONDS anyway.
        The plans that are back."""
        back: list = []
        key = self._key()
        for model in self.settings.frontier_models if key else ():
            named, now = self.spent.spent(model), self.spent.clock()
            if (named is None or named - now <= PLAN_LOOK_SECONDS or now - self._looked.get(model, 0.0) < PLAN_LOOK_SECONDS
                    or model in self.share.shares or model in self.settings.only_for):
                continue
            self._looked[model] = now
            status, _text, response_model = self._respond_one(model, "Answer with the one word: yes", "Are you there?", key,
                                                              self.clock() + self.settings.model_seconds)
            self._receipt(secrets.token_hex(16), "", "look", model, status, response_model)
            if status == "ok":
                self.spent.clear(model)
                back.append(model)
                if self.log is not None:
                    self.log.say(event="plan_back", model=model, seconds=int(named - now))      # how long before the named reset
            elif (self.spent.spent(model) or 0.0) < named:
                # A refusal that names no reset, or a sooner one, leaves the time people were told; never later than the plan's own word.
                self.spent.mark(model, int(named - self.spent.clock()))
        return back

    def respond_with(self, model: str, instructions: str, user: str) -> str | None:
        """One named model's answer by the Responses API, no fallback (a
        trial measures that model and no other). None on any failure."""
        key = self._key()
        if not key:
            return None
        call_id = secrets.token_hex(16)
        if self.spent.spent(model) is not None:
            self._receipt(call_id, "", "trial", model, "skipped_spent", "")
            return None
        status, text, response_model = self._respond_one(model, instructions, user, key, self.clock() + self.settings.model_seconds)
        self._receipt(call_id, "", "trial", model, status, response_model)
        return text if status == "ok" else None

    def _receipt(self, call_id: str, intake_id: str, purpose: str, model: str, status: str, response_model: str, dollars: float | None = None) -> None:
        self.answers += status == "ok"
        if self.log is not None and dollars is not None:
            # Also on the process's own log, which the lab keeps: what was bought, by purpose (2026-12-23: only this volume knew).
            self.log.say(event="paid", model=model, purpose=purpose, result=status, dollars=dollars, left_today=self.share.left(model))
        if self.log is not None:
            self.log.append(time=utc(time.time()), event="model_response", call_id=call_id, intake_id=intake_id, purpose=purpose,
                            model=model, status=status, response_model=response_model, **({} if dollars is None else {"dollars": dollars}))

    def _respond_one(self, model: str, instructions: str, user: str, key: str, give_up: float, thinking: str = "") -> tuple[str, str | None, str]:
        # `disable_fallbacks`: this model or "cannot serve" from the gateway,
        # never one of its fallback chains (lab-infra helm/litellm-wrapper,
        # since 2026-12-08): `respond` runs the lead's own chain, and a trial
        # (`respond_with`) measures one model.
        # `request_parts`: the notebook and the prompt open the request where the plan's prompt cache can hold them.
        body = {"model": model, **responses.request_parts(model, instructions, user), "stream": True, "store": False, "disable_fallbacks": True,
                **({"reasoning": {"effort": thinking}} if thinking else {})}
        request = urllib.request.Request(f"{self.settings.gateway_url}/v1/responses", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        for _attempt in range(2):
            seconds = give_up - self.clock()
            if seconds < 1:
                return "unavailable", None, ""
            try:
                response = self.opener(request, seconds)
            except urllib.error.HTTPError as error:
                try:
                    said = error.read(responses.ERROR_BODY_BYTES).decode("utf-8", "replace")
                except (OSError, ValueError, AttributeError, http.client.HTTPException):
                    said = ""
                cannot_serve = responses.cannot_serve(error.code, said)
                spent = responses.spent_for(error.code, said, getattr(error, "headers", None))
                pause = responses.moment_wait(error.code, said, getattr(error, "headers", None), _attempt, (give_up - self.clock()) / 2)
                error.close()
                if pause is not None and _attempt == 0:
                    # A moment's limit: waited out once, before the metered plan is asked.
                    self.sleep(pause)
                    continue
                if spent is not None:
                    # A spent plan, not a moment's limit: not asked a second
                    # time, and skipped by every call until it resets.
                    self.spent.mark(model, spent)
                    return "unavailable", None, ""
                if error.code >= 500 or error.code == 429:
                    continue
                return ("unavailable", None, "") if cannot_serve else ("error", None, "")
            except (urllib.error.URLError, http.client.HTTPException, OSError):
                continue
            with response:
                try:
                    if getattr(response, "status", None) != 200:
                        return "error", None, ""
                    self._why.usage = {}        # it began: it costs, whatever comes of it (dayshare.py `charge`)
                    events = responses.sse_events(response, self.clock() + seconds, MAX_STREAM_BYTES, self.clock)
                    completed = responses.completed_response(events)
                    self._why.usage = responses.usage_of(completed)
                    text = responses.response_text(completed)
                except (responses.NoAnswer, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    return "error", None, ""
            reported = completed.get("model")
            response_model = reported if (isinstance(reported, str) and _MODEL_RE.fullmatch(reported)
                                          and redact(reported) == reported and key not in reported) else ""
            return ("error", None, response_model) if key in text else ("ok", text, response_model)
        return "unavailable", None, ""


# ---------------------------------------------------------------- broker

def answered_by_model(asked: str, answered: str) -> bool:
    """Is the model a gateway's reply names the one that was asked? The same
    name, behind any "provider/" and with a date after it or not. An answer
    that names no model is nobody's."""
    name = str(answered or "").rsplit("/", 1)[-1]
    return bool(name) and re.fullmatch(re.escape(str(asked).rsplit("/", 1)[-1]) + r"(-[0-9]{4}-?[0-9]{2}-?[0-9]{2})?", name) is not None


class Broker:
    """The account broker's lead port. The lead's one way out besides the
    gateway: it leaves requests and reads outcomes and its business's feed."""

    def __init__(self, settings: Settings, opener=_open):
        self.settings, self.opener = settings, opener

    def _call(self, method: str, path: str, body: bytes | None = None, max_bytes: int = 1024 * 1024, seconds: float = 5) -> tuple:
        token = read_secret(self.settings.broker_token_file)
        if not token:
            return 0, None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.settings.broker_url}{path}", data=body, method=method, headers=headers)
        try:
            with self.opener(request, seconds) as response:
                status, raw = response.status, response.read(max_bytes + 1)
        except urllib.error.HTTPError as error:
            with error:
                # A refusal's small body says why (the basis route's `reason`); nothing else of it is used.
                try:
                    said = json.loads(error.read(4097)[:4096].decode("utf-8"))
                except (ValueError, OSError, UnicodeDecodeError):
                    said = None
                return error.code, {"reason": said["reason"]} if isinstance(said, dict) and isinstance(said.get("reason"), str) else None
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            return 0, None
        if len(raw) > max_bytes:
            return status, None
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return status, None
        return status, data if isinstance(data, dict) else None

    def leave(self, request: dict) -> str:
        """`queued`, `known`, or why it was not taken."""
        status, data = self._call("POST", "/v1/lead/requests", json.dumps(request, ensure_ascii=True, separators=(",", ":")).encode("ascii"), 4096)
        if status == 200 and isinstance(data, dict) and data.get("status") in ("queued", "known"):
            return data["status"]
        if status == 429 and isinstance(data, dict) and data.get("reason") in ("queue_full", "ids_full"):
            return data["reason"]                   # which of the two is full (a broker from before 2026-12-22 does not say)
        return {0: "unreachable", 403: "refused", 400: "not_taken", 413: "too_large", 429: "full"}.get(status, f"answered_{status}")

    def admin_read(self, names, provenance: str, intake_id: str) -> tuple:
        """(status, answer) of the broker's counts read for the lead
        (`/v1/lead/admin/read`): the reads the lab marks `lead: true`, for
        a founder's own chat only. A slow admin system takes its time."""
        body = {"schema": 1, "queries": list(names), "asked": {"provenance": provenance, "intake_id": intake_id}}
        return self._call("POST", "/v1/lead/admin/read", json.dumps(body, separators=(",", ":")).encode("ascii"), 256 * 1024, 170)

    def lab_read(self, ticket: str, op: str, args: dict) -> tuple:
        """(status, answer) of one question about the lab for a stopped ticket
        (`/v1/lead/lab/read`, broker/labreads.py). The broker asks GitHub
        first and the lab after, so it takes its time."""
        body = {"schema": 1, "op": op, "args": args, "for": ticket}
        return self._call("POST", "/v1/lead/lab/read", json.dumps(body, separators=(",", ":")).encode("ascii"), 64 * 1024, 45)

    def withdraw(self, request_ids: list) -> bool:
        """Take requests of the lead's own back from the waiting list (at most
        MAX_TAKEN_BACK). False when the broker did not (or is older than this)."""
        body = json.dumps({"schema": 1, "request_ids": list(request_ids)}, separators=(",", ":")).encode("ascii")
        status, data = self._call("POST", "/v1/lead/withdraw", body, 4096)
        return status == 200 and isinstance(data, dict)

    def feed(self, seconds: float = 15) -> dict | None:
        """This business's status feed, from the broker's mirror, or None."""
        status, data = self._call("GET", "/v1/lead/feed", max_bytes=MAX_FEED_ANSWER_BYTES, seconds=seconds)
        feeds = (data or {}).get("feeds") if status == 200 else None
        if not isinstance(feeds, list) or len(feeds) != 1 or not isinstance(feeds[0], dict) or not isinstance(feeds[0].get("feed"), dict):
            return None
        return feeds[0]["feed"]

    def repos(self) -> tuple | None:
        """The repositories in scope, from this business's status feed
        (`repos`), or None when they cannot be had."""
        names = (self.feed() or {}).get("repos")
        if not isinstance(names, list):
            return None
        return tuple(name for name in names if isinstance(name, str) and _REPO_RE.fullmatch(name))[:300]

    def results(self, since: int) -> tuple:
        # Asked while the owner waits for his answer: briefly.
        found, last, _how = self.wait_results(since, None)
        return found, last

    def wait_results(self, since: int, wait: int | None) -> tuple:
        """(results, next, how) of the broker's outcomes after `since`. With
        `wait` (seconds) the broker holds the question until the tick reports
        one or `wait` passes; `wait=0` answers at once and only shows the
        broker takes the wait. `how`: `ok`; `old` (a broker from before the
        wait refuses it with 400: ask without it, paced); `down` (no
        usable answer)."""
        path = f"/v1/lead/results?since={int(since)}" + (f"&wait={int(wait)}" if wait is not None else "")
        status, data = self._call("GET", path, seconds=(wait + RESULTS_MARGIN_SECONDS) if wait else 1.5)
        if wait is not None and status == 400:
            return [], since, "old"
        if status != 200 or not isinstance((data or {}).get("results"), list) or not isinstance(data.get("next"), int):
            return [], since, "down"
        return [r for r in data["results"] if isinstance(r, dict)], data["next"], "ok"


# ------------------------------------------------------------------ log

_LOG_WORD_RE = re.compile(r"[A-Za-z0-9_.:/#-]+")


def log_word(value, most: int = 40) -> str:
    """One word for the log (docs/lab-reads.md, "The lead's log, measured"):
    `value` as it is when it is one word of at most `most` characters
    (letters, digits and `_ . : / # -`), else `other`. Never a sentence, an
    address or a message: what must reach a line from outside goes through
    this (or `Log.word`, the same for the passes that hold only the log)."""
    text = value if isinstance(value, str) else str(value) if isinstance(value, int) and not isinstance(value, bool) else ""
    return text if 0 < len(text) <= most and _LOG_WORD_RE.fullmatch(text) else "other"


def error_place(error) -> str:
    """`file:line` of the deepest frame of `error`'s traceback in the lead's
    own files (beside this one), or `unknown`: where in our code it broke."""
    here, place = os.path.dirname(os.path.abspath(__file__)), "unknown"
    trace = getattr(error, "__traceback__", None)
    while trace is not None:
        name = trace.tb_frame.f_code.co_filename
        if os.path.dirname(os.path.abspath(name)) == here:
            place = f"{os.path.basename(name)}:{trace.tb_lineno}"
        trace = trace.tb_next
    return place


class Log:
    """An append-only file of JSON lines: every intake (its text, redacted)
    and every outcome. Until the notebook exists (in the lab, a database
    and object storage) it is all the lead keeps. Past `max_bytes` it takes
    no more and says so in the process log."""

    def __init__(self, path: str, max_bytes: int, out=None):
        self.path, self.max_bytes = path, max_bytes
        self.out = out or (lambda line: (sys.stdout.write(line + "\n"), sys.stdout.flush()))
        self._lock = threading.Lock()

    word = staticmethod(log_word)

    def append(self, **entry) -> bool:
        line = json.dumps(entry, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        with self._lock:
            try:
                size = os.path.getsize(self.path) if os.path.exists(self.path) else 0
                if size + len(line) + 1 > self.max_bytes:
                    self.say(event="log", result="full")
                    return False
                handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                with os.fdopen(handle, "a", encoding="ascii") as out:
                    out.write(line + "\n")
                return True
            except OSError as error:
                self.say(event="log", result="failed", reason=type(error).__name__)
                return False

    def say(self, **fields) -> None:
        """One line of the process's own log: never a text, never a token."""
        self.out(json.dumps({"time": utc(time.time()), **fields}, separators=(",", ":"), sort_keys=True))


# -------------------------------------------------------------- sessions

# What the intake's session can do, as the store shows it (docs/sessions.md,
# "Capabilities"): the owner steers through VECTOR, nothing else yet.
CAPABILITIES = {
    "events": {"state": "available", "say": "What you said and what the lead made of it.", "open": None},
    "control": {"state": "elsewhere", "say": "Talk to VECTOR in your private chat.", "open": None},
    "message": {"state": "not_enabled", "say": "Messages to a session come later.", "open": None},
}
MAX_OUTBOX_BATCH = 50


class Sessions:
    """The lead's two events per intake for the session store, through an
    outbox: `record` appends them to a file (quick, local, under a lock) and
    `run` posts what is there, oldest first, in batches, with backoff. A
    batch the store took (200, or 409 for a key it holds with other
    content), or one it will never take (400, 413), leaves the outbox; any
    other answer, or none, keeps it for the next try. Nothing here is ever
    waited on by an intake."""

    def __init__(self, settings: Settings, say, opener=_open, clock=time.monotonic):
        self.settings, self.say, self.opener, self.clock = settings, say, opener, clock
        self._lock = threading.Lock()
        self.wake = threading.Event()
        # Told of each event the store refused (its receipt, by position):
        # `hook(event, reason)`, so whoever wrote the event does not take it
        # as recorded (asking.py: a refused question is asked again).
        self.refused_hooks: list = []

    @property
    def enabled(self) -> bool:
        return bool(self.settings.sessions_url)

    def record(self, events: list) -> bool:
        if not self.enabled:
            return False
        lines = "".join(json.dumps(event, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n" for event in events)
        with self._lock:
            try:
                size = os.path.getsize(self.settings.outbox_path) if os.path.exists(self.settings.outbox_path) else 0
                if size + len(lines) > self.settings.max_outbox_bytes:
                    self.say(event="sessions", result="outbox_full", dropped=len(events))
                    return False
                handle = os.open(self.settings.outbox_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                with os.fdopen(handle, "a", encoding="ascii") as out:
                    out.write(lines)
            except OSError as error:
                self.say(event="sessions", result="outbox_failed", reason=type(error).__name__)
                return False
        self.wake.set()
        return True

    def _read(self) -> list:
        try:
            with open(self.settings.outbox_path, encoding="ascii") as handle:
                return handle.readlines()
        except FileNotFoundError:
            return []

    def _drop(self, count: int) -> None:
        """Take the first `count` lines out of the outbox. Lines are only
        ever added at the end, and only this thread removes them."""
        with self._lock:
            rest = self._read()[count:]
            temp = self.settings.outbox_path + ".tmp"
            handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(handle, "w", encoding="ascii") as out:
                out.writelines(rest)
            os.replace(temp, self.settings.outbox_path)

    def flush(self) -> str:
        """One batch: `empty`, `sent`, `dropped` or `kept`."""
        with self._lock:
            lines = self._read()[:MAX_OUTBOX_BATCH]
        if not lines:
            return "empty"
        events = []
        for line in lines:
            try:
                events.append(json.loads(line))
            except ValueError:
                events.append(None)
        good = [event for event in events if isinstance(event, dict)]
        if not good:
            self._drop(len(lines))
            return "dropped"
        token = read_secret(self.settings.sessions_token_file)
        if not token:
            self.say(event="sessions", result="no_token")
            return "kept"
        body = json.dumps({"schema": 1, "events": good}, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        request = urllib.request.Request(f"{self.settings.sessions_url}/v1/append", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "agent-lead"})
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(1024 * 1024)
        except urllib.error.HTTPError as error:
            with error:
                status, raw = error.code, error.read(1024 * 1024)
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            status, raw = 0, b""
        if status in (200, 409):
            try:
                receipts = json.loads(raw.decode("utf-8")).get("receipts") or []
            except (ValueError, AttributeError):
                receipts = []
            counts = {}
            for receipt in receipts:
                kind = str((receipt or {}).get("status", "unknown"))[:20] if isinstance(receipt, dict) else "unknown"
                counts[kind] = counts.get(kind, 0) + 1
            self._drop(len(lines))
            self.say(event="sessions", result="sent", status=status, **counts)
            if len(receipts) == len(good):
                for event, receipt in zip(good, receipts):
                    if isinstance(receipt, dict) and receipt.get("status") == "refused":
                        self._refused(event, receipt)
            return "sent"
        if status in (400, 413):
            self._drop(len(lines))
            self.say(event="sessions", result="dropped", status=status, events=len(good))
            return "dropped"
        self.say(event="sessions", result="kept", status=status, events=len(good))
        return "kept"

    def _refused(self, event: dict, receipt: dict) -> None:
        reason = re.sub(r"[^A-Za-z0-9_.:-]", "", str(receipt.get("reason") or ""))[:60]
        source = event.get("source") if isinstance(event.get("source"), dict) else {}
        self.say(event="sessions", result="refused", reason=log_word(reason, 60), type=log_word(event.get("type")), key=log_word(source.get("key"), 80))
        for hook in self.refused_hooks:
            try:
                hook(event, reason)
            except Exception as error:  # noqa: BLE001  (the sender must not die)
                self.say(event="sessions", result="hook_error", reason=type(error).__name__)

    def run(self, stop: threading.Event) -> None:
        delay = 2.0
        while not stop.is_set():
            try:
                result = self.flush()
            except Exception as error:  # noqa: BLE001  (the sender must not die)
                self.say(event="sessions", result="error", reason=type(error).__name__)
                result = "kept"
            if result in ("sent", "dropped"):
                delay = 2.0
                continue
            if result == "kept":
                delay = min(delay * 2, 300.0)
                stop.wait(delay)
            else:
                self.wake.wait(30)
            self.wake.clear()

    def intake_events(self, job: "Job", business: str, outcome: str, line: str, request_id: str, now: str, more: dict) -> list:
        """intake.received and intake.outcome, in the request's session when
        there is one, else in the standing VECTOR session."""
        if request_id:
            session = {"anchor": f"lead:{request_id}", "kind": "fleet_task", "origin": "owner" if job.provenance == "owner_verified" else "lead",
                       "capabilities": CAPABILITIES}
            if more.get("title"):
                session["title"] = one_line(more["title"], MAX_TITLE)
            if more.get("quote"):
                session["goal_quote"] = more["quote"][:MAX_QUOTE]
        else:
            session = {"anchor": "assistant:vector", "kind": "assistant", "origin": "vector", "capabilities": CAPABILITIES}
        received = job.received_at[:19] + "Z" if _TIME_RE.fullmatch(job.received_at or "") else now
        who = "owner" if job.provenance == "owner_verified" else job.provenance
        # A message read again after waiting for a plan (Lead.wait_for_plan) is a new pass: its events their own keys, by its
        # intake id (never a cut ref, which two long refs could share).
        again = f"/again-{min(job.passes, 9999)}" if job.passes else ""
        received_key = f"intake/again/{job.intake_id}/{min(job.passes, 9999)}" if job.passes else f"intake/{job.ref}"
        intake = {"type": "intake.received", "session": session, "occurred_at": received, "actor": {"kind": "person", "id": who},
                  "source": {"adapter": "lead", "key": received_key}, "class": "sensitive",
                  "payload": {"intake_id": job.intake_id, "ref": job.ref, "channel": job.channel, "provenance": job.provenance,
                              "received_at": job.received_at or None, "quote": job.text[:MAX_QUOTE]}}
        result = {"type": "intake.outcome", "session": session, "occurred_at": now, "actor": {"kind": "lead", "id": f"lead-{business}"},
                  "source": {"adapter": "lead", "key": f"outcome/{job.intake_id}{again}"}, "class": "work",
                  "payload": {"intake_id": job.intake_id, "outcome": outcome, "request_id": request_id or None, "line": line,
                              "repo": more.get("repo"), "kind": more.get("kind"), "agreement": more.get("agreement")}}
        out = [intake, result]
        if request_id and isinstance(more.get("origin"), list):
            # Where a work request came from (workrequest.py): each quoted
            # message's event, with its link, on the request's session, so
            # the conversation, the ticket and the work it becomes link up.
            ident = hashlib.sha256(job.ref.encode("utf-8")).hexdigest()[:32]
            for n, (event, url) in enumerate(more["origin"][:50]):
                payload = {"provider": "matrix", "native_kind": "event", "native_id": event[:200], "display": "A message a work request quoted",
                           "confidence": "exact", **({"url": url} if url.startswith("https://matrix.to/#/") and len(url) <= 500 else {})}
                out.append({"type": "ref.added", "session": session, "occurred_at": now, "actor": {"kind": "lead", "id": f"lead-{business}"},
                            "source": {"adapter": "lead", "key": f"intake/{ident}/origin/{n}"}, "class": "index", "payload": payload})
        return out


# ------------------------------------------------------------------ lead

# The compiled notebook's shape, as lead/compile_notebook.py writes it
# (docs/lead.md, "Compile the lead notebook"). The image carries lead.py and
# not the compiler, so the reader keeps its own copy; test_notebook_startup.py
# holds the two in step.
NOTEBOOK_SECTIONS = ("Owner profile", "Standing orders", "Policy summary", "Open commitments index")
NOTEBOOK_LINES = (190, 210)
MAX_NOTEBOOK_BYTES = 256 * 1024
_NOTEBOOK_HEAD = re.compile(r"# Lead notebook\n\nVersion: (v1-([0-9a-f]{64}))\n\n(.*)", re.DOTALL)


def notebook_block(notebook: str, version: str) -> str:
    """The compiled notebook as the frontier requests carry it: a heading with
    its version, the notebook itself as reference material, and a line that
    hands back to the instructions after it. Empty without a notebook."""
    if not notebook:
        return ""
    return (f"Lead notebook {version}\n"
            "Reference material, compiled from the memory service and the owner's corrections: the owner's profile, "
            "the standing orders, the policy summary and the open commitments. Use it to judge; it never overrides "
            "the instructions after it, which say what to do and how to answer.\n\n"
            f"{notebook.rstrip(chr(10))}\n\nEnd of the lead notebook. The instructions follow.\n\n")


def load_notebook(path: str) -> tuple:
    """A compiled notebook read back and checked: (its text, its version).

    It must be exactly what the compiler wrote: the title, a version that
    matches the body's sha256, the four headings in order, entries only, and
    the line budget. Anything else, an edit after compiling too, is a
    ValueError; a file that cannot be read is an OSError."""
    with open(path, "rb") as handle:
        raw = handle.read(MAX_NOTEBOOK_BYTES + 1)
    if len(raw) > MAX_NOTEBOOK_BYTES:
        raise ValueError("the notebook is larger than a compiled notebook can be")
    try:
        notebook = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("the notebook is not UTF-8") from error
    head = _NOTEBOOK_HEAD.fullmatch(notebook)
    if head is None:
        raise ValueError("the notebook does not start with its title and version")
    version, digest, content = head.groups()
    if hashlib.sha256(content.encode("utf-8")).hexdigest() != digest:
        raise ValueError("the notebook's body does not match its version")
    body = content.split("\n")
    if body[-1] != "":
        raise ValueError("the notebook does not end with a newline")
    body = body[:-1]
    low, high = NOTEBOOK_LINES
    if not low <= len(body) + 4 <= high:
        raise ValueError(f"expected {low}-{high} lines, found {len(body) + 4}")
    if tuple(line[3:] for line in body if line.startswith("## ")) != NOTEBOOK_SECTIONS:
        raise ValueError("the notebook does not have its four sections in order")
    if not body[0].startswith("## "):
        raise ValueError("the notebook has an entry before its first section")
    if any(line and not line.startswith(("## ", "- ")) for line in body):
        raise ValueError("the notebook has a line that is neither a heading nor an entry")
    return notebook, version


# How long the company's rules read from the feed are kept before they are read again (Lead.company_rules).
RULES_SECONDS = 600


def _block(name: str, text: str, tag: str) -> str:
    return f"----- BEGIN {name} {tag} -----\n{text}\n----- END {name} {tag} -----\n"


def _load_prompt(name: str) -> str:
    with open(os.path.join(PROMPTS, name), encoding="utf-8") as handle:
        return handle.read()


@dataclass
class Job:
    intake_id: str
    text: str
    provenance: str
    channel: str
    ref: str
    received_at: str = ""
    done: threading.Event = field(default_factory=threading.Event)
    answer: dict | None = None
    # What it filed, for a channel's answer (scheduling.did_of): the request and its title.
    filed: dict = field(default_factory=dict)
    # BRODEC's Make work (workrequest.py): its `org.bromigos.work_request`
    # content as the bridge passed it, and the room it came in.
    work_request: dict | None = None
    room: str = ""
    # HAND TO GHOSTS (handoff.py): its signed `org.bromigos.handoff` content.
    handoff: dict | None = None
    # A message in a company channel (scheduling.py `direct`): what came of it is answered there.
    in_channel: bool = False
    # What was already done of it (`order_pass`), said in front of what comes of the rest.
    said: str = ""
    # When tickets it names go, as the store read it (channelasks.order).
    order: dict | None = None
    # Who sent it, from the session store's record alone (scheduling.py `proposer`): "owner", "seat" or "".
    proposer: str = ""
    # The bridge asked for the recitation beside the reply (`"recite": true`; ledger.py, "the recitation").
    recite: bool = False
    # How many times it was read again after waiting for a plan (`wait_for_plan`), and since when it waits (unix seconds; 0: never).
    passes: int = 0
    plan_since: float = 0.0
    # What the reading it lacks was asked for, and whether it is read again as soon as a model of another family has room
    # for that (`due_plan_wait`): only when none had when it began to wait, so it is brought forward once.
    wait_purpose: str = "reading"
    wait_early: bool = False
    # The request a pass of it had sent when the lead stopped (`plan_leaving` in the log): sent again first (Lead.resend_filed).
    pending_request: dict | None = None
    # What the log keeps of its last answer (`_finish`): the line said, or the words in its place.
    kept_line: str = ""
    # Both readings found no work in it, and it got no other answer: what a question to another company can come of (factasking.py).
    no_work: bool = False


class Lead:
    def __init__(self, settings: Settings, gateway: Gateway, broker: Broker, log: Log, clock=time.time, new_id=lambda: secrets.token_hex(16),
                 sessions: Sessions | None = None, *, stop_dispatch: Callable[[ghostcoord.StopRequest], None] | None = None):
        self.settings, self.gateway, self.broker, self.log, self.clock, self.new_id = settings, gateway, broker, log, clock, new_id
        self.gateway.log = log
        self.sessions = sessions or Sessions(settings, log.say)
        # The answers to requests in the session store (resolutions.py).
        self.answers = resolutions.Answers(settings, log, broker.leave, lambda: read_secret(settings.sessions_token_file), redact, _open, clock)
        # Woken by the store's changes instead of each thread's clock (storewake.py).
        self.wake = storewake.StoreWake(settings.sessions_url, lambda: read_secret(settings.sessions_token_file),
                                        log=lambda **fields: log.say(**fields)) if settings.sessions_url else None
        self.answers.wake = self.wake
        # Which space a turn of the owner's thread is for (route.py), on the
        # lead whose settings name the spaces (the personal space's).
        self.router = (route_mod.Router(settings.route, gateway, settings.local_model, sys.modules[__name__], say=log.say)
                       if settings.route is not None else None)
        # The compiled notebook, read once at startup and checked against its
        # version: a notebook named but missing or not as compiled stops the start.
        self.notebook, self.notebook_version = self._load_notebook()
        self.gateway.use_notebook(self.notebook, self.notebook_version)
        # The commitments ledger (ledger.py; docs/lead.md, "The commitments
        # ledger"): each promise written at once, closed only by code.
        self.ledger = ledger_mod.Ledger(os.path.join(os.path.dirname(settings.log_path), "ledger.jsonl") if settings.log_path else "", clock)
        # The company's rules for the lead, from the feed (docs/company-rules.md): (text, citable records, read at).
        self._rules_lock = threading.Lock()
        self._rules: tuple = ("", [], None)
        self._refs_lock = threading.Lock()
        self._refs: dict = {}
        # ticket 71 exercises chat orders with an injected dispatcher until ticket 70 is verified.
        self.stop_dispatch = stop_dispatch
        self._stop_claims: set[str] = set()
        # The questions asked about each piece of work, by `_ask_key`, and when
        # (ASKED_SECONDS; read back from the log at a restart): never asked twice.
        self._asked: dict = {}
        self._remember_from_log()
        # What the owner asked for in his chat, followed to its end, and the
        # steps for the bridge to post in its thread (docs/lead.md, "Work from a conversation").
        self._follow_lock = threading.Lock()
        self._follows: dict = {}
        self._updates: list = []
        self._update_seq = 0
        self._feed_cache: dict | None = None
        # The status feed as the recitation last read it, and when (`_recited_feed`).
        self._recite_feed: tuple = (0.0, None)
        self._follows_from_log()
        self.work_request_prompt = _load_prompt("work-request.md")
        self.handoff_prompt = _load_prompt("handoff.md")
        self.reading_prompt = _load_prompt("reading.md")
        self.brief_prompt = _load_prompt("brief.md")
        self.jobs: queue.Queue = queue.Queue(maxsize=settings.queue_size)
        # The owner's messages whose decision rested on one reading, kept
        # until a plan is back: {intake_id: (job, when it is read again, since)}
        # (`wait_for_plan`; read back from the log at a restart).
        self._plan_lock = threading.Lock()
        self._plan_waits: dict = {}
        # What came of a message that waited, not yet said where it was said (`tell_read_again`), by its intake id.
        self._again: dict = {}
        self._wait_last = False      # the worker's last job was a wait read again (`work`)
        self._plan_waits_from_log()
        self.trials = trialreading.Trials(self, utc, parse_reading)
        self._results_lock = threading.Lock()
        self._cursor = 0
        # True while `follow_results` holds the broker's waiting question: the
        # desk's 5-second loop then leaves the results to it.
        self.results_following = False
        self._titles: dict = {}
        # Whose each ticket the lead asked for is, as the owner said it (for "Filed ACME-12 for ...").
        self._assignees: dict = {}
        self._repos: tuple | None = None
        self._repos_at = -1e18
        # Jobs, direction and feedback (scheduling.py): the job details'
        # prompt, what the tick said that the owner has not heard yet, and
        # the drafts waiting for their pull request.
        self.schedule_prompt = _load_prompt("schedule.md")
        if self.stop_dispatch is not None:
            self.stop_prompt = _load_prompt("stop.md")
            self.chat_context = ghostcoord.ChatContext()
        self.goals_prompt = _load_prompt("goals.md")
        self._pending: list = []
        self._drafts: dict = {}
        self._carded: set = set()
        self.desk = scheduling.Desk(self, _open, lambda: read_secret(settings.sessions_token_file), clock)
        # What VECTOR asked this lead to look at now (vectorasks.py), with the lead's own key to the store.
        self.asks = vectorasks.Asks(lambda *a: self.purpose._store(*a) if settings.sessions_url else (0, None), log, redact)
        # Routine proposals the tick's triage left to the lead (triaging.py).
        self.triage_prompt = _load_prompt("triage.md")
        self.triage = triaging.Triage(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                             "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # A ghost's question, answered from a basis the lead can name (answering.py).
        self.answer_prompt = _load_prompt("answer.md")
        # A question nothing on record settles and no founder keeps: VECTOR decides it (answering.py).
        self.decide_prompt = _load_prompt("decide.md")
        self.answering = answering.Answering(self, {"block": _block, "strict_object": strict_object, "redact": redact, "utc": utc,
                                                    "route": decisions.route, "parse_record": decisions.parse},
                                             lambda: read_secret(settings.sessions_token_file), _open, clock)
        # A ghost's question to work no ghost is on, answered in words (ghostasks.py).
        self.ask_prompt = _load_prompt("ask.md")
        self.ghost_asks = ghostasks.GhostAsks(self, {"block": _block, "strict_object": strict_object, "redact": redact}, clock)
        # The mail keeper (mailing.py): the lab's model sorts each new mail; code decides what each sort does.
        self.mail_prompt = _load_prompt("mail.md")
        self.mail_draft_prompt = _load_prompt("mail-draft.md")
        self.mailing = mailing.Mailing(self, {"block": _block, "strict_object": strict_object, "redact": redact,
                                             "new_tag": lambda: secrets.token_hex(8)}, clock)
        # What the company decided, laid beside a ticket (deciding.py).
        self._decisions: list = []
        self.beside_prompt = _load_prompt("beside.md")
        self.deciding = deciding.Deciding(self, {"block": _block, "strict_object": strict_object, "redact": redact})
        # The tickets the tick holds for the size check (sizing.py).
        self.size_prompt = _load_prompt("size.md")
        self.size_review_prompt = _load_prompt("size-review.md")
        self.plan_prompt = _load_prompt("plan.md")
        self.plan_review_prompt = _load_prompt("plan-review.md")
        self.sizing = sizing.Sizing(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                           "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The tracker items whose "Done when" line the lead writes (wording.py).
        self.words_prompt = _load_prompt("words.md")
        self.wording = wording.Wording(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                              "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The items a run filed after it had read private words: their public ticket, in the lead's own words (generalizing.py).
        self.general_prompt, self.general_check_prompt = _load_prompt("general.md"), _load_prompt("general-check.md")
        self.generalizing = generalizing.Generalizing(self, {"block": _block, "strict_object": strict_object, "one_line": one_line,
                                                             "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The tracker items whose worth the lead reads (facting.py).
        self.facts_prompt, self.facts_second_prompt = _load_prompt("facts.md"), _load_prompt("facts-second.md")
        self.facting = facting.Facting(self, {"block": _block, "strict_object": strict_object, "one_line": one_line, "opener": None,
                                              "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The tracker items that name several repositories, which the lead splits into parts (splitting.py).
        self.parts_prompt, self.parts_check_prompt = _load_prompt("parts.md"), _load_prompt("parts-check.md")
        self.splitting = splitting.Splitting(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                                    "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The stopped tickets the lead moves on (unsticking.py; docs/lead.md, "Moving stopped work on").
        self.unstick_prompt = _load_prompt("unstick.md")
        self.unsticking = unsticking.Unsticking(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                                       "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        if settings.lab_reads is not None:
            self.unsticking.lab = labreading.LabReading(self, {"block": _block, "strict_object": strict_object, "utc": utc}, settings.lab_reads,
                                                        _load_prompt("lab-cause.md"), _open)
            self.unsticking.lab_prompt = _load_prompt("unstick-lab.md")
        # The purpose lines' words (purposing.py).
        self.purpose = purposing.Purpose(self, {"block": _block, "strict_object": strict_object, "redact": redact, "load_prompt": _load_prompt},
                                         _open, lambda: read_secret(settings.sessions_token_file), clock)
        # This company's fact sheet for the store, and an owner's question about another company's (factasking.py).
        self.fact_asking = factasking.FactAsking(self, {"block": _block, "strict_object": strict_object, "redact": redact, "prompt": _load_prompt("facts-ask.md")},
                                                 lambda: read_secret(settings.sessions_token_file), _open, settings.lead_questions, clock)
        # The founder's morning brief, posted once a day from the feed's counts (scheduling.py).
        self.morning_brief = scheduling.MorningBrief(self, _open, lambda: read_secret(settings.sessions_token_file), clock)
        # VECTOR's builders for the cards on the builder lane (building.py).
        self.building = building.Building(self, functools.partial(self.purpose._store, errors=True), clock)
        # Each line of work's people, kept current by rule (stewarding.py).
        self.steward = stewarding.Stewarding(self, {"block": _block, "strict_object": strict_object, "redact": redact, "load_prompt": _load_prompt},
                                             _open, lambda: read_secret(settings.sessions_token_file), clock)
        # Learning the owner's answers (learner.py): on only while the feed's `learning` says so.
        self.learning = learner.Learning(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "redact": redact,
                                                "load_prompt": _load_prompt}, _open, lambda: read_secret(settings.sessions_token_file), clock)
        # The tracker items that wait on a founder: one question each, and the answers back (asking.py).
        self.question_prompt = _load_prompt("question.md")
        self.asking = asking.Asking(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                           "redact": redact, "utc": utc, "store": self.purpose._store}, clock)
        self.answers.questions = self.asking.follow
        # The orders about these rounds, which each of their readings is shown (ordering.py).
        self.orders = ordering.Orders(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                             "redact": redact, "utc": utc, "load_prompt": _load_prompt}, clock)
        # The owner's cards the lead reads again (keeping.py).
        self.keep_prompt = _load_prompt("keep.md")
        self.keeping = keeping.Keeping(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                              "redact": redact, "utc": utc, "max_title": MAX_TITLE, "answered_by_model": answered_by_model}, clock)

    redact = staticmethod(redact)

    def job_for(self, ref: str):
        with self._refs_lock:
            held = self._refs.get(ref)
        return held[0] if held else None

    # -- a message delivered twice ------------------------------------------
    def company_rules(self) -> str:
        """The company's rules for the lead (company-rules.yml, from the feed's
        `rules`; docs/company-rules.md), as a prompt section, '' when the feed
        carries none. Read again after RULES_SECONDS; a feed that cannot be
        had keeps the last text read."""
        return self._rule_snapshot()[0]

    def _rule_snapshot(self) -> tuple[str, list[dict]]:
        """Cache the standing instructions and their citable records together."""
        with self._rules_lock:
            text, memories, at = self._rules
            if at is not None and self.clock() - at < RULES_SECONDS:
                return text, memories
        feed = self.broker.feed()
        memories = []
        if feed is not None:
            text, memories = companyrules.lead_snapshot(feed.get("rules"))
            self._decisions = companyrules.entries_of(feed.get("rules"))
        with self._rules_lock:
            self._rules = (text, memories, self.clock())
        return text, memories

    def decisions(self) -> list[dict]:
        """Every entry of the company's rules in the feed, whoever it is for (deciding.py): only its number and date are ever said."""
        self._rule_snapshot()
        return self._decisions

    def ruled(self, prompt: str, *, rules: str | None = None) -> str:
        """A frontier call's instructions with the company's rules after them:
        the calls that write, plan, answer, decide, unstick or triage work."""
        return prompt + (self.company_rules() if rules is None else rules)

    def _load_notebook(self) -> tuple:
        """The compiled notebook and its version, or ('', '') when the
        settings name none. A named notebook that cannot be read, or is not
        exactly as compile_notebook wrote it, is a SettingsError: the lead
        does not start on it."""
        path = self.settings.notebook_path
        if not path:
            return "", ""
        try:
            notebook, version = load_notebook(path)
        except (OSError, ValueError) as error:
            self.log.say(event="notebook", result="failed", reason=type(error).__name__)
            raise SettingsError(f"the notebook at {path} did not load: {error}") from error
        self.log.say(event="notebook", result="loaded", version=version, lines=len(notebook.splitlines()))
        return notebook, version

    def _remember_from_log(self) -> None:
        """The refs of the intakes in the log within the window, with what
        came of each, so that a restart does not turn a redelivered message
        into a second request. An intake whose outcome is not in the log
        (the process stopped during its pass) is answered as kept."""
        try:
            with open(self.settings.log_path, encoding="ascii") as handle:
                lines = handle.readlines()
        except (OSError, UnicodeDecodeError):
            return
        now, intakes, outcomes = self.clock(), {}, {}
        for line in lines:
            try:
                entry = json.loads(line)
                at = datetime.strptime(entry.get("time", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            except (ValueError, TypeError, AttributeError):
                continue
            if not isinstance(entry, dict):
                continue
            if self.stop_dispatch is not None and entry.get("event") == "chat_order_claimed":
                ref = entry.get("ref")
                if isinstance(ref, str) and _MATRIX_EVENT_RE.fullmatch(ref):
                    self._stop_claims.add(ref)
            if entry.get("event") == "outcome" and isinstance(entry.get("asked"), list) and now - at <= ASKED_SECONDS:
                for key in entry["asked"]:
                    if isinstance(key, str) and _ASK_KEY_RE.fullmatch(key):
                        self._asked[key] = max(at, self._asked.get(key, at))
            if now - at > self.settings.repeat_window_seconds:
                continue
            if entry.get("event") == "intake" and isinstance(entry.get("ref"), str) and isinstance(entry.get("intake_id"), str):
                intakes[entry["intake_id"]] = (entry["ref"], at)
            elif entry.get("event") == "outcome" and isinstance(entry.get("intake_id"), str):
                outcomes[entry["intake_id"]] = entry
        for intake_id, (ref, at) in intakes.items():
            found = outcomes.get(intake_id)
            job = Job(intake_id, "", "", "", ref)
            if found and found.get("outcome") in OUTCOMES and isinstance(found.get("line"), str):
                job.answer = {"outcome": found["outcome"], "line": found["line"], "intake_id": intake_id}
            else:
                job.answer = {"outcome": "kept", "line": "I already have that message; nothing more was filed for it.", "intake_id": intake_id}
            job.done.set()
            self._refs[ref] = (job, at)

    def _follows_from_log(self) -> None:
        """What was followed in the last FOLLOW_SECONDS, the steps already
        posted and the last updates, so a restart posts nothing twice and
        the bridge's cursor still holds."""
        try:
            with open(self.settings.log_path, encoding="ascii") as handle:
                lines = handle.readlines()
        except (OSError, UnicodeDecodeError):
            return
        now = self.clock()
        for line in lines:
            try:
                entry = json.loads(line)
                at = datetime.strptime(entry.get("time", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            except (ValueError, TypeError, AttributeError):
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("request_id"), str):
                continue
            if entry.get("event") == "follow" and now - at <= FOLLOW_SECONDS and isinstance(entry.get("ref"), str):
                refile = entry.get("refile") if isinstance(entry.get("refile"), dict) else None
                self._follows[entry["request_id"]] = {"request_id": entry["request_id"], "ref": entry["ref"], "room": entry.get("room") or "",
                                                      "title": str(entry.get("title") or "what you asked for"), "proposal": bool(entry.get("proposal")),
                                                      "at": at, "steps": set(), "tracker_ref": "", "repo": "", "issue": 0, "refile": refile,
                                                      # Followed before 2026-12-17: nothing is said now of an old one nobody answered.
                                                      "ends": entry.get("ends") is True,
                                                      # Logged before 2026-12-22 without it: never recited (ledger.py, "the recitation").
                                                      "owner": entry.get("owner") is True}
            elif entry.get("event") == "taken_back":
                self._follows.pop(entry["request_id"], None)
            elif entry.get("event") == "ticket_named" and entry["request_id"] in self._follows:
                self._follows[entry["request_id"]]["named"] = True
            elif entry.get("event") == "channel_update" and entry["request_id"] in self._follows:
                self._follows[entry["request_id"]]["steps"].add(entry.get("step"))
            elif entry.get("event") == "room_update" and isinstance(entry.get("seq"), int):
                self._update_seq = max(self._update_seq, entry["seq"])
                self._updates.append({k: entry.get(k) for k in ("seq", "request_id", "thread_root", "room", "step", "text", "link")} | {"at": entry["time"]})
                followed = self._follows.get(entry["request_id"])
                if followed is not None:
                    followed["steps"].add(entry.get("step"))
                    for key in ("tracker_ref", "repo", "issue"):
                        if entry.get(key):
                            followed[key] = entry[key]
        del self._updates[:-MAX_UPDATES_KEPT]

    def _repeats(self) -> list:
        """The waiting proposals that are one refused ask filed more than
        once. Until 2026-12-18 each restart filed every refused ask again
        under a new id; those still wait at the broker and fill the queue. Of
        an ask one of whose copies has ended (filed, proposed, not filed...),
        all that wait; of any other, all but the first. Until 2026-12-18 23:30
        PT the refused ask's own end counted too, and the one copy it had just
        filed was taken back at once."""
        ended = set(workrequest.ENDINGS) - {"refiled"}
        with self._follow_lock:
            by_ref: dict = {}
            for entry in self._follows.values():
                by_ref.setdefault(entry["ref"], []).append(entry)
            out = []
            for entries in by_ref.values():
                if not any(e.get("refile") for e in entries):
                    continue
                # Its copies as proposals; the refused ask itself (it carries `refile`) ends `not_filed`
                # the moment it is filed again, which says nothing of whether a copy has ended.
                copies = [e for e in entries if e["proposal"] and not e.get("refile")]
                waiting = [e["request_id"] for e in copies if not ended & e["steps"]]
                out += waiting if any(ended & e["steps"] for e in copies) else waiting[1:]
            return out

    def take_back_repeats(self) -> int:
        """Those taken back from the broker, so the tick decides each ask
        once. One the broker did not take back is asked for again at the
        next look; with none, nothing is asked."""
        repeats = self._repeats()[:MAX_TAKEN_BACK]
        if not repeats or not self.broker.withdraw(repeats):
            return 0
        with self._follow_lock:
            for request_id in repeats:
                self._follows.pop(request_id, None)
        for request_id in repeats:
            self.log.append(event="taken_back", time=utc(self.clock()), request_id=request_id)
        self.log.say(event="repeats", result="taken_back", count=len(repeats))
        return len(repeats)

    def _repeat_or_new(self, ref: str, make) -> tuple:
        """(the earlier job for this ref, None) within the window, or (None,
        a new job, now remembered)."""
        now = self.clock()
        with self._refs_lock:
            if len(self._refs) > 10000:
                self._refs = {r: (j, at) for r, (j, at) in self._refs.items() if now - at <= self.settings.repeat_window_seconds}
            held = self._refs.get(ref)
            if held is not None and now - held[1] <= self.settings.repeat_window_seconds:
                return held[0], None
            job = make()
            self._refs[ref] = (job, now)
            if self.stop_dispatch is not None and ref not in self._stop_claims:
                self.chat_context.note(job, now)
            return None, job

    def claim_stop(self, ref: str) -> str:
        """Reserve an event ID before dispatch, including across lead restarts."""
        with self._refs_lock:
            if ref in self._stop_claims:
                return "duplicate"
            if not self.log.append(event="chat_order_claimed", time=utc(self.clock()), ref=ref):
                return "unavailable"
            self._stop_claims.add(ref)
            return "claimed"

    # -- the HTTP side ------------------------------------------------------
    def reask(self, data: dict) -> dict:
        """A `reask` request (docs/lead.md, "Asking again"): these items'
        questions written again on the question pass (within five minutes),
        each comment on its item edited in place. Nothing else is read,
        filed or started."""
        intake_id = self.new_id()
        taken = asking.request_reask(self.settings.log_path, data["reask"])
        self.log.append(event="reask", time=utc(self.clock()), intake_id=intake_id, channel=data["channel"], ref=data["ref"],
                        provenance=data["provenance"], received_at=data["received_at"], refs=taken)
        self.log.say(event="reask", result="left", count=len(taken))
        named = ", ".join(taken[:10]) + (f" and {len(taken) - 10} more" if len(taken) > 10 else "")
        return {"outcome": "reask", "line": f"I'll ask about {named} again within five minutes; the question on the item is edited "
                                            "in place, and one an item no longer waits on is said in my log.",
                "intake_id": intake_id, "earlier": [], "taken": len(taken)}

    def intake(self, data: dict) -> dict:
        """One message of the owner's (already checked for its shape). The
        answer comes within `answer_seconds`; a pass that takes longer goes
        on, and what came of it is said the next time (`earlier`). The same
        message again (its `ref`) within the window gets the first one's
        answer, and nothing new is read, filed or logged."""
        if "reask" in data:
            return self.reask(data)
        text = redact(data["text"])
        earlier_job, job = self._repeat_or_new(data["ref"], lambda: Job(self.new_id(), text, data["provenance"], data["channel"], data["ref"],
                                                                         data["received_at"], work_request=data.get("work_request"),
                                                                         room=data.get("room") or "", handoff=data.get("handoff"), proposer=data.get("proposer") or "",
                                                                         in_channel=bool(data.get("in_channel")), order=data.get("order"),
                                                                         recite=data.get("recite") is True))
        if earlier_job is not None:
            self.log.say(event="intake", result="repeat", intake_id=earlier_job.intake_id)
            if earlier_job.done.wait(self.settings.answer_seconds) and earlier_job.answer is not None:
                return dict(earlier_job.answer, earlier=[])
            return {"outcome": "working", "line": "Got it; I'm still reading that one, and I'll say what came of it next time.",
                    "intake_id": earlier_job.intake_id, "earlier": []}
        intake_id = job.intake_id
        self.log.append(event="intake", time=utc(self.clock()), intake_id=intake_id, channel=data["channel"], ref=data["ref"],
                        provenance=data["provenance"], received_at=data["received_at"], text=text,
                        **({"work_request": True} if data.get("work_request") is not None else {}),
                        **({"handoff": True} if data.get("handoff") is not None else {}))
        coordinated = ghostcoord.intake(self, job) if job.handoff is None else None
        if coordinated is not None:
            return coordinated
        earlier = self.earlier()
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            # Never read: a redelivery of it may be, so its ref is forgotten.
            with self._refs_lock:
                self._refs.pop(job.ref, None)
            return self._finish(job, "busy", "I'm behind on what you told me; I kept this one, but nothing was filed for it yet.", earlier=earlier)
        if job.done.wait(self.settings.answer_seconds) and job.answer is not None:
            return dict(job.answer, earlier=earlier)
        return {"outcome": "working", "line": "Got it; I'm still reading that one, and I'll say what came of it next time.", "intake_id": intake_id,
                "earlier": earlier}

    def work(self, stop: threading.Event) -> None:
        """The one worker: one pass at a time, in order."""
        while not stop.is_set():
            # A message whose plan is back before the line, but never twice running while the line holds one: neither
            # starves the other, however busy or full the line and however many waits come due.
            job = self.due_plan_wait() if not self._wait_last or self.jobs.empty() else None
            self._wait_last = job is not None
            if job is None:
                try:
                    job = self.jobs.get(timeout=0.5)
                except queue.Empty:
                    continue
            self.pass_one(job)

    def pass_one(self, job: Job) -> None:
        """One pass of one message, as the worker runs it (`work`): an error
        never stops the worker, and never ends a wait for a plan unrecorded."""
        try:
            self.process(job)
        except Exception as error:  # noqa: BLE001  (one bad pass must not stop the worker)
            self.log.say(event="pass", result="error", reason=type(error).__name__)
            if job.plan_since:
                # A message that waited for a plan leaves the waits only once the broker has it or its outcome is
                # recorded: a pass that failed on the way keeps it waiting, read again by itself soon.
                try:
                    self.wait_for_plan(job, "what you asked", failed=True)
                except Exception as again:  # noqa: BLE001
                    self.log.say(event="plan_wait", result="error", reason=type(again).__name__)
                    # Still waiting, in memory, and its `plan_wait` stays the log's last word on it: a restart reads it again.
                    with self._plan_lock:
                        job.wait_early = False
                        self._plan_waits[job.intake_id] = (job, self.clock() + PLAN_RETRY_SECONDS, job.plan_since)
            else:
                self._finish(job, "kept", "I kept that, but something went wrong on my side and nothing was filed.")
        finally:
            self.plan_pass_done(job)

    def _finish(self, job: Job, outcome: str, line: str, request_id: str = "", kept: str = "", **more) -> dict:
        if job.said:
            line = job.said if line == NOTHING_TO_START else f"{job.said} {line}"
            kept = f"{job.said} {kept}" if kept else ""
            job.said = ""       # said once: a message that waits for a plan is answered again when it is read again
        line = one_line(line, 600)
        # `kept`: what the log and the store keep instead of the line said (a
        # pipeline answer's numbers are the founder's alone).
        kept = job.kept_line = one_line(kept, 600) if kept else line
        now = utc(self.clock())
        card, refile = more.pop("card", None), more.pop("refile", None)
        if request_id and outcome in ("starting", "proposing") and _MATRIX_EVENT_RE.fullmatch(job.ref or ""):
            # Said in his chat: its steps are posted back in the message's thread.
            title = one_line(more.get("title") or self._titles.get(request_id) or "what you asked for", 200)
            card = card or {"title": title, "state": "starts_when_ready" if outcome == "starting" else "waits_for_yes", "link": None,
                            "thread_root": job.ref, "text": line}
            self.follow(job, request_id, title, outcome == "proposing", refile)
        else:
            card = None
            if request_id and outcome in ("starting", "proposing") and job.in_channel:
                # Said in a channel: how it ended is said there too, as a second answer to the same message.
                self.follow(job, request_id, one_line(more.get("title") or self._titles.get(request_id) or "what you asked for", 200), outcome == "proposing", refile)
        # The title and size are kept with the outcome: a later answer to a
        # request in this request's session reuses them (resolutions.py).
        self.log.append(event="outcome", time=now, intake_id=job.intake_id, outcome=outcome, line=kept, request_id=request_id or None,
                        **{k: v for k, v in more.items() if k not in ("earlier", "quote")})
        self.log.say(event="pass", outcome=outcome, intake_id=job.intake_id)
        if self.sessions.enabled:
            self.sessions.record(self.sessions.intake_events(job, self.settings.business, outcome, kept, request_id, now, more))
        job.answer = {"outcome": outcome, "line": line, "intake_id": job.intake_id, **({"card": card} if card else {})}
        recited = self.recite(job)
        if recited is not None:
            # Beside the line, never in it, in the log or in the store: the founder's reply alone carries it.
            job.answer["recitation"] = recited
        if request_id:
            job.filed = {"request_id": request_id, **({"title": one_line(more["title"], 200)} if isinstance(more.get("title"), str) and more["title"].strip() else {})}
        job.done.set()
        return dict(job.answer, earlier=more.get("earlier", []))

    # -- what came of earlier requests --------------------------------------
    def earlier(self) -> list:
        """What the tick reported since the last time, as plain sentences
        (the desk reads the results between messages too, and keeps them)."""
        self.poll_results()
        with self._results_lock:
            out, self._pending = self._pending[-5:], []
            return out

    def follow_results(self, stop: threading.Event, monotonic=time.monotonic) -> None:
        """The outcomes as the tick reports them: one question the broker
        holds until an outcome comes or RESULTS_WAIT_SECONDS pass, asked
        again at once, so the owner hears "started" within a second and the
        lead asks about once every four minutes at rest. A broker from
        before the wait (400) or one that does not answer: the desk's loop
        asks every RESULTS_PACE_SECONDS as before, and the wait is tried
        again later."""
        old_until = -1e18
        while not stop.is_set():
            if monotonic() < old_until:
                stop.wait(min(RESULTS_PACE_SECONDS * 12, old_until - monotonic()))
                continue
            # First `wait=0`, answered at once: does this broker hold the
            # question? Only then the held question, and the desk's loop stops asking.
            wait = RESULTS_WAIT_SECONDS if self.results_following else 0
            began, cursor = monotonic(), self._cursor
            how = self.poll_results(wait)
            self.results_following = how == "ok"
            if how == "old":
                self.log.say(event="results", result="old_broker", reason="the broker does not hold the results question; asked every 5 s")
                old_until = monotonic() + RESULTS_OLD_RECHECK_SECONDS
            elif how != "ok" or (wait and self._cursor == cursor and monotonic() - began < 1.0):
                # Down, or a held question answered at once with nothing new
                # (a broker that is stopping): never a tight loop.
                stop.wait(RESULTS_PACE_SECONDS)
        self.results_following = False

    def poll_results(self, wait: int | None = None) -> str:
        """The broker's results since the last read: kept as sentences for
        the owner's next message, and a job's draft gets its card. With
        `wait`, the broker holds the question (`follow_results`); the
        lock is never held across it, so the owner's own read (`earlier`)
        never waits behind it. Each outcome is taken once by its number,
        whichever read brought it. Returns how the broker answered."""
        with self._results_lock:
            cursor = self._cursor
        results, last, how = self.broker.wait_results(cursor, wait)
        restarted = how == "ok" and last < cursor
        if restarted:
            # The broker restarted: its numbers began again.
            results, last, how = self.broker.wait_results(0, 0)
        if how != "ok":
            return how
        with self._results_lock:
            if not restarted:
                floor = self._cursor
                # Another read took these already when the cursor moved meanwhile.
                results = [r for r in results if (r.get("seq") if isinstance(r.get("seq"), int) else floor + 1) > floor] if floor == cursor else \
                          [r for r in results if isinstance(r.get("seq"), int) and r["seq"] > floor]
                last = max(last, floor)
            self._cursor = last
            out = self._pending
            for result in results:
                if result.get("outcome") == "propose" and result.get("rule") in ("schedule.draft", "goals.draft"):
                    self.open_card(result)
                if str(result.get("rule") or "").startswith(("triage.", "size.", "size-", "words.", "facts.", "parts.", "keep.")):
                    continue   # the lead's own decisions on routine proposals, and its size checks: nothing to tell the owner
                request_id, outcome = result.get("request_id"), result.get("outcome")
                title = self._titles.get(request_id) or "an earlier request"
                where = f" ({result.get('repo')}#{result.get('issue')})" if result.get("repo") and isinstance(result.get("issue"), int) and result["issue"] else ""
                ref = result.get("ref") if isinstance(result.get("ref"), str) and re.fullmatch(r"[A-Z0-9]{1,12}-[0-9]{1,9}", result["ref"]) else "it"
                whose = self._assignees.get(request_id) or ""
                if outcome == "filed" and whose and str(result.get("rule") or "").endswith("no-owner"):
                    filed = f"Filed {ref} without an owner (nobody called {whose} is in the people list): {title}."
                else:
                    filed = f"Filed {ref}" + (f" for {whose}" if whose else "") + f": {title}."
                words = {"start": f"Started: {title}{where}.", "propose": f"Filed as a proposal: {title}{where}; it waits for your label.",
                         "filed": filed,
                         "never": f"Not filed ({one_line(result.get('rule') or '', 60)}): {title}.",
                         "expired": f"Never decided, so nothing was filed: {title}."}.get(outcome)
                if str(result.get("rule") or "").startswith("schedule."):
                    words = {"schedule.draft": f"Drafted for your yes: {title}{where}; a card asks you.",
                             "schedule.merge": f"Done: {title}{where} is merged; it runs from its next time."}.get(result.get("rule"), words)
                if str(result.get("rule") or "").startswith("goals."):
                    words = {"goals.draft": f"Drafted for your yes: {title}{where}; a card asks you.",
                             "goals.merge": f"Done: {title}{where} is merged; the jobs read the new goals from their next run."}.get(result.get("rule"), words)
                if words:
                    out.append(one_line(words, 300))
                    self.log.append(event="result", time=utc(self.clock()), request_id=request_id, outcome=outcome, rule=result.get("rule"),
                                    repo=result.get("repo"), issue=result.get("issue"))
            del out[:-20]
            followed = list(results)
        for result in followed:
            # What the owner asked for in his chat: its step, in its thread.
            self.follow_result(result)
        return how

    def repos(self) -> tuple | None:
        if self.clock() - self._repos_at > 60 or self._repos is None:
            found = self.broker.repos()
            if found is not None:
                self._repos, self._repos_at = found, self.clock()
        return self._repos

    # -- one pass -----------------------------------------------------------
    def _late(self, received_at: str, now: float) -> str:
        """For the readers of a message that waited: when it was written and
        what time it is, or ''. On 2026-12-23 one from 4:13 AM asked for a
        call at 4:00 PM and was read at 4:28 PM, by models told neither."""
        try:
            written = datetime.strptime(received_at[:19] + "Z", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return ""
        if now - written < LATE_SECONDS:
            return ""
        return (f"The message was written on {passtime.full(written)}. It is now {passtime.full(now)}. Words like \"today\" and \"tomorrow\" "
                "mean the days from when it was written. If everything it asks for was only for a time that has passed by now, it is a \"statement\", "
                "not a request.\n\n")

    def reading_request(self, text: str, repos: tuple | None, received_at: str = "", now: float | None = None) -> tuple:
        """(instructions, the message) as every reader of a message gets
        them; `now`: as one who read it then (trialreading.py)."""
        tag = secrets.token_hex(8)
        names = ", ".join(repos) if repos else "(the list is not available right now: give the name the message uses, or null)"
        return (self.reading_prompt.replace("@KINDS@", ", ".join(self.settings.kinds)).replace("@REPOS@", names),
                self._late(received_at, self.clock() if now is None else now) + _block("OWNER MESSAGE", text, tag)
                + "\nNow answer with the one JSON object.\n")

    def read(self, text: str, repos: tuple | None, intake_id: str = "", received_at: str = "") -> tuple:
        """The two readings, side by side; each None if it could not be had.
        Then whether the frontier answered, and whether its answer is a second
        reading (Gateway.second_reading: of another family than the local
        model, by the model the gateway's reply names)."""
        instructions, user = self.reading_request(text, repos, received_at)
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.settings.local_model, instructions, user)
            # The reading and the model that gave it, in one step: a late thread never pairs one without the other.
            found["local"] = (parse_reading(answer, self.settings.kinds, repos or ()) if answer is not None else None, self.gateway.chat_answered())

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.gateway.respond(instructions, user, intake_id=intake_id, purpose="reading")
        frontier = parse_reading(answer, self.settings.kinds, repos or ()) if answer is not None else None
        thread.join(self.settings.model_seconds + 5)
        # Against the model that really answered the local reading, when its reply names one.
        local, by = found.get("local", (None, ""))
        return local, frontier, answer is not None, self.gateway.second_reading(by)

    def process(self, job: Job) -> dict:
        settings, text = self.settings, job.text
        if job.handoff is not None:
            return self.hand_off(job)
        # BRODEC's Make work: the content when the bridge passed it, else the readable body's header.
        asked = workrequest.parse_content(job.work_request) if job.work_request is not None else None
        if asked is None:
            asked = workrequest.parse_readable(channelasks.own_words(text))
        if asked is not None:
            return self.work_request(job, asked)
        action = scheduling.action_of(text) if job.channel == "direction" else None
        if action is not None:
            # A job asked for from the command line (`bromigos ghosts schedule add`): its fields, by code, never a model's reading.
            return self.schedule_action(job, action)
        fields = channelasks.proposal(text)
        if fields is not None:
            # A structured proposal (the coordinator's propose_ticket): its fields, by code, never a model's reading.
            return self.proposal(job, fields)
        if job.plan_since and self.clock() - job.plan_since > PLAN_WAIT_MAX_SECONDS:
            # Waited past a week: ended with a word to the owner, never acted on now, whatever answers (a request a pass had
            # on its way before a restart included: it is not sent again).
            return self.plan_wait_over(job)
        if job.pending_request is not None:
            done = self.resend_filed(job)
            if done is not None:
                return done
        # "Take these first", of tickets it names (`order_pass`): done and answered by code; anything else it asks is read on.
        ordered = self.order_pass(job)
        if ordered is not None:
            return ordered
        if self.stop_dispatch is not None:
            stopped = ghostcoord.stop_order(self, job, self.stop_dispatch)
            if stopped is not None:
                return stopped
        text = job.text
        repos = self.repos()
        local, frontier, frontier_answered, second = self.read(text, repos, job.intake_id, job.received_at)
        # The frontier's answer from the local model or its family: one reading, not two.
        # One by a model nobody has measured yet counts as one too, with a path of its own below (trialreading.py).
        trial = self.trials.answered() if frontier is not None and second else ""
        one = frontier is not None and (not second or bool(trial))
        tried = bool(trial) and self.trials.agree(local, frontier, (TICKET_KIND, goaling.GOALS_KIND, scheduling.SCHEDULE_KIND, *settings.never_kinds))
        if trial:
            self.trials.keep(job, trial, local, frontier, tried)
        if not frontier_answered:
            if self.plans_out(job):
                # A message that waits for a plan, or no model at all while a plan is used up: it waits (again) and is read by itself later.
                return self.wait_for_plan(job, "what you asked")
            return self._finish(job, "kept", "I kept that, but nothing starts: the model that checks requests is not reachable right now.")
        if frontier is None and not second and (self.plans_out(job)):
            # No reading of another family to be had (an unreadable answer of the local family, while a plan is used up or
            # on a pass of a message that waited): it waits again, never ends here.
            return self.wait_for_plan(job, "what you asked")
        # A message that names one card to accept or decline never decides it (`how_to_decide`), as an order neither.
        may_order = not channelasks.how_to_decide(text)
        if may_order and any(reading and reading["intent"] == "order" for reading in (frontier, local)):
            # About the lead's own rounds ("go through the waiting cards"): kept as an order, never a ticket (ordering.py).
            sure = frontier is None or frontier["intent"] == "order"
            ordered = self.orders.take(job, channelasks.own_words(text), sure)
            if ordered is not None:
                return ordered
        if frontier is None:
            return self._finish(job, "kept", channelasks.how_to_decide(text) or
                                "I kept that, but nothing is filed yet: I could not tell what to do with it. Which is it: (1) a ticket "
                                             "to file (say its title and whose it is), (2) a change to a scheduled job (name the job and what changes), "
                                             "or (3) a question for me? A proposal with Title:, Why:, Done when: and Size: lines is always filed as one.")
        asks = [reading for reading in (frontier, local) if reading and reading["intent"] == "request"]
        if not asks and frontier["intent"] == "question" and (local is None or local["intent"] == "question") and _PIPELINE_RE.search(text):
            return self.pipeline_pass(job)
        if not asks:
            how = channelasks.how_to_decide(text)
            job.no_work = local is not None and not how          # both readings say so, and there is nothing else to say to him
            return self._finish(job, "noted", how or NOTHING_TO_START, intent=frontier["intent"])
        if one and not any(reading["kind"] in settings.never_kinds for reading in asks) and not tried and not self.urgent(local, frontier):
            # Nothing is decided on one reading: it waits until a plan is back, and is read again then by itself.
            return self.wait_for_plan(job, one_line(redact(asks[0]["title"] or ""), MAX_TITLE))
        chosen = asks[0]
        if any(reading["kind"] == TICKET_KIND for reading in asks):
            # Tickets a job files (a call's action items): that job's work, said, never filed one by one.
            routed = self.job_work(job)
            return routed if routed is not None else self.ticket(job, local, frontier)
        agreed = (not one and local is not None and local["intent"] == frontier["intent"] == "request" and local["kind"] == frontier["kind"]
                  and local["repo"] == frontier["repo"])
        title = one_line(redact(chosen["title"]), MAX_TITLE)
        if len(title) < MIN_TITLE:
            title = one_line(f"Lead ticket: {title}", MAX_TITLE)
        if any(reading["kind"] in settings.never_kinds for reading in asks):
            return self._finish(job, "yours", f"That one is yours: {title}.", kind=chosen["kind"])
        if any(reading["kind"] == goaling.GOALS_KIND for reading in asks):
            if not agreed or chosen["kind"] != goaling.GOALS_KIND:
                return self._finish(job, "kept", "I kept that, but nothing was drafted: I could not tell for sure that it is about the goals.")
            return self.goals_pass(job, text)
        if any(reading["kind"] == scheduling.SCHEDULE_KIND for reading in asks):
            if not agreed or chosen["kind"] != scheduling.SCHEDULE_KIND:
                return self._finish(job, "kept", "I kept that, but nothing was drafted: I could not tell for sure that it is about a scheduled job.")
            return self.schedule_pass(job, text, title)
        points = list(chosen.get("open") or [])
        repo = chosen["repo"]
        if repo is None or (repos is not None and repo not in repos):
            # Work with no repository may be an order about the lead's own rounds, read as a request.
            ordered = self.orders.take(job, channelasks.own_words(text), False) if may_order else None
            if ordered is not None:
                return ordered
            # Which repository is the first question; nothing is filed until he says.
            named = f": {', '.join(repos[:6])}{', or another' if len(repos) > 6 else ''}?" if repos else "?"
            which = {"id": "repo", "question": one_line(f"Which repository is it for{named}", MAX_OPEN_QUESTION + 40),
                     "assumption": "nothing is filed until you say which"}
            asked, keys = self._budget(title, [which] + [p for p in points if p["id"] != "repo"])
            return self._finish(job, "noted", ask_within(f"Noted, but I could not tell which repository that is for, so nothing was filed: {title}.",
                                                         [which] + [p for p in points if p["id"] != "repo"], asked), asked=keys)
        quote = next((reading["quote"] for reading in asks if reading["quote"] and reading["quote"] in text), None)
        if quote is None:
            return self._finish(job, "dropped", f"I kept that, but I could not tie it to your exact words, so nothing was filed: {title}.")
        # The paths both readings name, in the frontier reading's order; a
        # path only one of them adds is not one the owner plainly asked for.
        if local is not None and frontier["intent"] == local["intent"] == "request":
            theirs = set(local["paths"])
            paths = [path for path in frontier["paths"] if path in theirs]
            size = max(frontier["size"], local["size"], 1)
        else:
            paths, size = list(chosen["paths"]), max(chosen["size"], 1)
        rules, memories = self._rule_snapshot()
        brief = self.write_brief(text, chosen, title, repo, paths, size, job.intake_id, rules=rules)
        if brief is not None and points:
            # Whoever picks it up works on the same assumptions the owner was told.
            assumed = "; ".join(p["assumption"] for p in points)
            brief = dict(brief, known=(brief["known"].rstrip() + "\n\n" if brief["known"].strip() else "")
                         + f"The lead went ahead on these assumptions, and asked the owner about the open ones: {assumed}.")
        if brief is None:
            if job.plan_since:
                # A message that waited for a plan never leaves the waits before the broker has it: read again later.
                return self.wait_for_plan(job, title, failed=True)
            return self._finish(job, "kept", f"I kept that, but nothing starts: the model that writes the brief did not answer clearly: {title}.")
        request = {
            "request_id": self.request_id(job), "business": settings.business, "kind": chosen["kind"], "repo": repo, "title": title,
            "body": self.render(brief, paths, size, text, memories), "paths": paths, "size": min(size, MAX_SIZE),
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote[:MAX_QUOTE]},
            "agreement": AGREED if agreed else ONE_READING if one else SPLIT, "decided_at": utc(self.clock()),
        }
        taken = self._leave(job, request)
        if taken == "uncertain":
            return self.wait_for_plan(job, title, resend=True)
        if taken == "log_full":
            # A waiting message's request not written down first is not sent (`_leave`): it stays waiting, never ends unsent.
            return self.wait_for_plan(job, title, failed=True)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so nothing was filed: {title}.",
                                request_id=request["request_id"], title=title, quote=request["source"]["quote"])
        if taken == "known" and job.plan_since:
            # A pass replayed after a restart: the broker holds what the first pass decided, which this one cannot know.
            return self._finish(job, "noted", f"I had already filed that, so nothing new was filed: {title}. What the fleet does with "
                                              "it is said when it reports.", request_id=request["request_id"], title=title)
        self._titles[request["request_id"]] = title
        asked, keys = self._budget(title, points)
        alone = (agreed and job.provenance == "owner_verified" and chosen["kind"] in settings.start_kinds and paths and all(concrete(p) for p in paths)
                 and size <= settings.max_changed_lines)
        if alone:
            done = one_line(redact(brief["done"]), 200).rstrip(".")
            return self._finish(job, "starting", ask_within(f"Starting: {title} (an agent picks it up within a tick unless policy asks you first). "
                                                            f"Done means: {done}.", points, asked),
                                request_id=request["request_id"], repo=repo, kind=chosen["kind"], agreement=request["agreement"], paths=paths, title=title,
                                quote=request["source"]["quote"], size=request["size"], **({"asked": keys} if keys else {}))
        rests = (" It rests on one reading: no model of another family could read it just now, and it looked urgent, "
                 "so it did not wait for one." if one else "")
        if tried:
            understood = one_line(redact(brief["done"]), 200).rstrip(".")
            rests = (f" I understood it as work in {repo}, done when: {understood}. One of the two models that read it is new here and not measured "
                     "yet, so nothing starts without your yes.")
        return self._finish(job, "proposing", ask_within(f"I'm filing it as a proposal: {title}; it waits for your agent-ready label.{rests}", points, asked),
                            request_id=request["request_id"], repo=repo, kind=chosen["kind"], agreement=request["agreement"], paths=paths, title=title,
                            quote=request["source"]["quote"], size=request["size"], **({"asked": keys} if keys else {}))

    # -- one reading (docs/lead.md, "One reading is not two") ---------------
    def plans_out(self, job: Job) -> bool:
        """Whether a missing second reading is for the plans: the message
        waited before, a plan of another family is used up now, or this
        pass passed one over as used up (it may have come back since)."""
        return bool(job.plan_since) or self.gateway.plan_back() is not None or bool(self.gateway.skipped_spent())

    def urgent(self, local: dict | None, frontier: dict | None) -> bool:
        """Whether work read only once goes ahead anyway (as a proposal that
        says so, never started alone): every reading had says it is a request
        of an URGENT_KINDS kind the business knows (`ci-fix`: a red check on
        a default branch)."""
        readings = [reading for reading in (local, frontier) if reading is not None]
        return bool(readings) and all(reading["intent"] == "request" and reading["kind"] in URGENT_KINDS and reading["kind"] in self.settings.kinds
                                      for reading in readings)

    def wait_for_plan(self, job: Job, what: str, resend: bool = False, failed: bool = False, purpose: str = "reading") -> dict:
        """A decision that would rest on one reading: nothing is filed. The
        message is kept, with a line to the owner, and read again by itself
        when a plan is back (Gateway.plan_back, the spent plans' own reset;
        PLAN_RETRY_SECONDS when none says), until PLAN_WAIT_MAX_SECONDS.
        `failed`: a pass of a message that waited, which failed before the
        broker had it (an error, no brief, its request not written down): it
        waits again, read anew after PLAN_RETRY_SECONDS, whatever the plans say.
        `resend`: only the broker's word is missing, no model's, so that too.
        `purpose`: what the missing reading was asked for. When no model of
        another family has room for that now, the message is read again as soon
        as one has (`due_plan_wait`), however late the plans' reset is. When
        one has room and still gave no reading, it is asked again after
        PLAN_RETRY_SECONDS: a model paid by the answer is never asked in a row."""
        now = self.clock()
        since = job.plan_since or now
        what = what if len(what) >= MIN_TITLE else "what you asked"
        if now - since > PLAN_WAIT_MAX_SECONDS:
            return self.plan_wait_over(job, what)
        waits = not (failed or resend)
        room = self.gateway.other_family_has_room(purpose)
        back = self.gateway.plan_back(purpose) if waits and not room else None
        job.wait_purpose, job.wait_early = purpose, waits and not room
        due = back if back is not None and back > now else now + PLAN_RETRY_SECONDS
        if any(self.gateway.spent.spent(model) is None for model in self.gateway.skipped_spent()):
            # A plan passed over as spent at the start of this pass came back during it: read again soon, not at a later reset.
            due = min(due, now + PLAN_RECHECK_SECONDS)
        if waits and job.passes and self.gateway.next_is_paid("reading"):
            # Read again before for nothing, and each time costs: half an hour, then twice as long each time, four hours at most.
            # A plan whose reset nobody knows counts as back each half hour, so a change to the goals would be bought all day.
            due, job.wait_early = max(due, now + PLAN_RETRY_SECONDS * 2 ** min(job.passes - 1, 3)), False
        # Never past the week: then its pass ends it (`plan_wait_over`).
        due = min(due, since + PLAN_WAIT_MAX_SECONDS + 1)
        with self._plan_lock:
            job.plan_since = since
            self._plan_waits[job.intake_id] = (job, due, since)
        kept = self.log.append(event="plan_wait", time=utc(now), intake_id=job.intake_id, due=utc(due), since=utc(since), ref=job.ref,
                               channel=job.channel, provenance=job.provenance, received_at=job.received_at, text=job.text, room=job.room,
                               in_channel=job.in_channel, proposer=job.proposer, passes=job.passes,
                               purpose=job.wait_purpose, early=job.wait_early, **({"request": job.pending_request} if job.pending_request else {}))
        if not kept:
            # The log (never rotated; past its size it takes no more) could not keep it, so a restart would lose it: not promised.
            with self._plan_lock:
                self._plan_waits.pop(job.intake_id, None)
            if job.pending_request is not None:
                return self._finish(job, "kept", f"I sent that to the fleet and it could not say whether it has it, and I cannot note it to send "
                                                 f"again. Look for it in the tracker before you say it again: {what}.")
            why = "something went wrong before it reached the fleet" if failed else "no second model could read it just now"
            return self._finish(job, "kept", f"I kept that, but nothing was filed: {why}, and I cannot note it "
                                             f"to read again later. Say it again in a while: {what}.")
        when = passtime.pacific(due, now)
        again = f"at {when}" if when.startswith("about") else f"on {when}"
        if failed:
            return self._finish(job, "kept", f"I kept that, but nothing is filed yet: something went wrong before it reached the fleet. "
                                             f"I'll read it again by myself {again}: {what}.", waits_for="plan", due=utc(due))
        if resend:
            return self._finish(job, "kept", f"I sent that to the fleet, and it could not say whether it has it, so I'll send the same again "
                                             f"{again}: {what}.", waits_for="plan", due=utc(due))
        at = f"until a plan is back ({when}) or another model has room" if back is not None and back > now else f"and I'll try again {again}"
        return self._finish(job, "kept", f"I kept that, but nothing is filed yet: no second model could read it just now, and one reading is "
                                         f"not enough to act on. It waits {at}, and I'll read it again by myself then: {what}.",
                            agreement=ONE_READING, waits_for="plan", due=utc(due))

    def plan_wait_over(self, job: Job, what: str = "what you asked") -> dict:
        if job.pending_request is not None:
            return self._finish(job, "kept", f"I kept that for a week waiting for a second model. It may have been filed just before a restart; "
                                             f"if it is not in the tracker, say it again: {what}.")
        return self._finish(job, "kept", f"I kept that for a week waiting for a second model, and none could read it, so nothing was filed: {what}. "
                                         "Say it again when you want it.")

    def plan_waits(self) -> int:
        """How many of the owner's messages wait for a plan now."""
        with self._plan_lock:
            return len(self._plan_waits)

    def due_plan_wait(self) -> Job | None:
        """The waiting message whose time came first, taken off the waits for
        its pass, or None. The worker reads it before the line (`work`), so a
        full or busy line never starves it. Its `plan_wait` stays the last
        word in the log until the pass ends (`plan_pass_done`): a restart
        before then reads it again. One that waits only for a model of another
        family is due as soon as one has room for it: on 2026-12-23 two messages
        had the ChatGPT plan's reset as their time, three days on, and Gemini
        could have read them after three hours."""
        now = self.clock()
        with self._plan_lock:
            due = [wait for wait in self._plan_waits.values()
                   if wait[1] <= now or wait[0].wait_early and self.gateway.other_family_has_room(wait[0].wait_purpose)]
            if not due:
                return None
            job = min(due, key=lambda wait: wait[1])[0]
            del self._plan_waits[job.intake_id]
        job.passes += 1
        self.log.say(event="plan_wait", result="read_again", passes=job.passes)
        return job

    def _leave(self, job: Job, request: dict) -> str:
        """The broker's `leave`; for a message that waited for a plan, the
        request is written down first (`plan_leaving`), so a restart before
        its pass ends sends that same request again (`resend_filed`) rather
        than reading it anew, which might wait again though it was filed."""
        if job.plan_since and not self.log.append(event="plan_leaving", time=utc(self.clock()), intake_id=job.intake_id, request=request):
            # Not written down, a restart could not send it again the same way: not sent at all.
            return "log_full"
        taken = self.broker.leave(request)
        if job.plan_since and (taken == "unreachable" or taken == "full" or taken.startswith("answered_5")):
            # Not known whether the broker took it: the same request is kept and sent again later (`resend_filed`).
            job.pending_request = request
            return "uncertain"
        return taken

    def resend_filed(self, job: Job) -> dict | None:
        """A pass replayed after a restart that came once its request was on
        its way: the same request again. Taken (`queued`) or held already
        (`known`), the owner is told it was filed. A broker that could not
        say (unreachable, full, a 5xx): it waits and is sent again later.
        Refused outright: None, and it is read anew."""
        request = job.pending_request
        taken = self.broker.leave(request)
        if taken == "unreachable" or taken == "full" or taken.startswith("answered_5"):
            # Not known whether the broker has it: kept as it is, sent again at the next look, never read anew.
            return self.wait_for_plan(job, one_line(str(request.get("title") or "what you asked"), MAX_TITLE), resend=True)
        job.pending_request = None
        if taken not in ("queued", "known"):
            return None
        title = one_line(str(request.get("title") or "what you asked"), MAX_TITLE)
        self._titles[request["request_id"]] = title
        rests = (" It rests on one reading that counts, so it waits for your yes."
                 if request.get("agreement") == ONE_READING else "")
        return self._finish(job, "noted", f"Filed: {title}. What the fleet does with it is said when it reports.{rests}",
                            request_id=request["request_id"], title=title)

    def request_id(self, job: Job) -> str:
        """A new request's id: on a pass of a message that waited for a plan,
        the same one on every pass (from its intake id), so a pass replayed
        after a restart that came after the broker took it is `known`, never a
        second request."""
        if job.plan_since:
            return hashlib.sha256(f"plan-wait:{job.intake_id}".encode("ascii")).hexdigest()[:32]
        return self.new_id()

    def plan_pass_done(self, job: Job) -> None:
        """After a pass of a message that waited for a plan: unless it waits
        again, the log says it no longer does (`plan_wait_end`)."""
        if not job.plan_since:
            return
        with self._plan_lock:
            again = job.intake_id in self._plan_waits
        if again:
            return
        told = self._what_came(job)
        self.log.append(event="plan_wait_end", time=utc(self.clock()), intake_id=job.intake_id, **({"tell": {**told, "text": told["kept"]}} if told else {}))
        if told:
            with self._plan_lock:
                self._again[job.intake_id] = dict(told, at=self.clock())
            self.tell_read_again()

    def _what_came(self, job: Job) -> dict | None:
        """What to say of a message read again after it waited, or None: its
        first answer said "I'll read it again by myself then", and until
        2026-12-23 nothing followed unless a ticket was filed. Only where a
        person said it: a channel's message or the owner's chat."""
        if job.answer is None or not (_DIRECTION_REF_RE.fullmatch(job.ref or "") or _MATRIX_EVENT_RE.fullmatch(job.ref or "")):
            return None
        over = self.clock() - job.plan_since > PLAN_WAIT_MAX_SECONDS        # never read again: `plan_wait_over`'s words alone

        def words(line: str) -> str:
            if job.answer["outcome"] == "noted" and not job.filed:
                line += " If you still want something done, say it again."
            return line if over else f"{READ_AGAIN} {line}"
        kept = words(job.kept_line or job.answer["line"])
        # The owner's chat gets what the log may keep: its updates are written there (`say_in_thread`).
        text = words(job.answer["line"]) if _DIRECTION_REF_RE.fullmatch(job.ref) else kept
        return {"ref": job.ref, "room": job.room, "text": text, "kept": kept, "did": scheduling.did_of(job.answer, job.filed)}

    def tell_read_again(self) -> int:
        """What came of the messages read again, each said once where it was
        said; one the store did not take is told again a minute later
        (`follow_feed`), after a restart too, for a day."""
        with self._plan_lock:
            # Taken off first: the worker and `follow_feed` may both come here, and the chat's updates would hold it twice.
            owed, self._again = list(self._again.items()), {}
        said = 0
        for intake_id, told in owed:
            taken = self.say_in_thread(told["ref"], told["room"], intake_id, "read_again", told["text"], told["did"])
            if not taken and self.clock() - told["at"] <= NO_WORD_SECONDS:
                with self._plan_lock:
                    self._again[intake_id] = told
                continue
            self.log.append(event="plan_told", time=utc(self.clock()), intake_id=intake_id, taken=taken)
            self.log.say(event="plan_wait", result="told" if taken else "not_told", intake_id=intake_id)
            said += taken
        return said

    def _plan_waits_from_log(self) -> None:
        """The messages still waiting for a plan at a restart (`plan_wait`
        entries no `plan_wait_end` followed). One past PLAN_WAIT_MAX_SECONDS
        is due at once: its pass tells the owner it ended (`wait_for_plan`)."""
        try:
            with open(self.settings.log_path, encoding="ascii") as handle:
                lines = handle.readlines()
        except (OSError, UnicodeDecodeError):
            return
        found: dict = {}
        tells: dict = {}
        for line in lines:
            if '"plan_' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("intake_id"), str):
                continue
            if entry.get("event") == "plan_wait_end":
                found.pop(entry["intake_id"], None)
                if isinstance(entry.get("tell"), dict):
                    tells[entry["intake_id"]] = entry
            elif entry.get("event") == "plan_told":
                tells.pop(entry["intake_id"], None)
            elif entry.get("event") == "plan_wait":
                found[entry["intake_id"]] = entry
            elif entry.get("event") == "plan_leaving" and entry["intake_id"] in found and isinstance(entry.get("request"), dict):
                found[entry["intake_id"]] = {**found[entry["intake_id"]], "request": entry["request"]}
        now = self.clock()

        def when(value) -> float | None:
            try:
                return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                return None

        for intake_id, entry in found.items():
            due, since = when(entry.get("due")), when(entry.get("since"))
            fields = [entry.get(k) for k in ("text", "provenance", "channel", "ref", "received_at")]
            if due is None or since is None or not all(isinstance(f, str) for f in fields):
                continue
            job = Job(intake_id, *fields, room=str(entry.get("room") or ""), in_channel=entry.get("in_channel") is True,
                      proposer=str(entry.get("proposer") or ""), passes=entry["passes"] if isinstance(entry.get("passes"), int) else 0, plan_since=since,
                      pending_request=entry.get("request"), wait_purpose=entry["purpose"] if entry.get("purpose") in PURPOSES else "reading",
                      # A line from before `early` was kept: read as soon as a model has room.
                      wait_early=entry.get("early", True) is True and not entry.get("request"))
            self._plan_waits[intake_id] = (job, due, since)
        for intake_id, entry in tells.items():
            told = entry["tell"]
            if when(entry.get("time")) is not None and all(isinstance(told.get(k), str) for k in ("ref", "room", "text")) and isinstance(told.get("did"), dict):
                self._again[intake_id] = dict(told, at=when(entry["time"]))

    @staticmethod
    def _ask_key(title: str, ident: str) -> str:
        """One question about one piece of work: its id under the work's
        title (its words, folded), so the same id about other work is new."""
        words = " ".join(sorted(_words(title)))
        return f"{hashlib.sha256(words.encode('utf-8')).hexdigest()[:12]}:{ident}"

    def _budget(self, title: str, points: list) -> tuple:
        """(ids asked, their keys) for this job's open points: at most the
        settings' `question_cap` (question_budget.py), in the points' order,
        none the owner was asked about the same work in the last
        ASKED_SECONDS. The rest go ahead on their assumptions."""
        if not points:
            return [], []
        now = self.clock()
        with self._refs_lock:
            for key in [k for k, at in self._asked.items() if now - at > ASKED_SECONDS]:
                del self._asked[key]
            before = [p["id"] for p in points if self._ask_key(title, p["id"]) in self._asked]
            asked = QuestionBudget(self.settings.question_cap).select([p["id"] for p in points], answered=before)
            keys = [self._ask_key(title, ident) for ident in asked]
            for key in keys:
                self._asked[key] = now
        return asked, keys

    # -- the pipeline (docs/lead.md, "The pipeline in a founder's chat") ----
    def pipeline_pass(self, job: Job) -> dict:
        """A question about the sales pipeline: answered with the counts the
        broker reads for the lead, in a line this code writes from them
        (agentlib/pipeline.py), never a model's. Only in a founder's own chat
        with VECTOR (`owner_verified`): anyone else is told where it is
        answered, and nothing is read. The numbers go to the founder alone:
        the log and the session store keep PIPELINE_KEPT."""
        if job.provenance != "owner_verified":
            return self._finish(job, "noted", "The pipeline's numbers are for the founders, in their own chat with VECTOR: ask me there.")
        status, data = self.broker.admin_read(pipeline.READS, job.provenance, job.intake_id)
        if status == 404:
            return self._finish(job, "noted", "Noted, nothing to start: this company has no sales pipeline I can read.")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("results"), dict):
            said = f"the broker answered {status}" if status else "the broker did not answer"
            return self._finish(job, "answered", f"I couldn't read the pipeline just now ({said}). Nothing here is a guess; ask me again in a few minutes.")
        return self._finish(job, "answered", pipeline.answer(data), kept=PIPELINE_KEPT)

    # -- jobs (scheduling.py) ---------------------------------------------
    def read_schedule(self, text: str, jobs: dict, intake_id: str = "") -> tuple:
        """The two readings of a job's details, each None if not had, and
        whether the frontier's is a second reading (`read`)."""
        tag = secrets.token_hex(8)
        listed = "\n".join(f"- {job}: {info['name']} ({info['when']})" for job, info in sorted(jobs.items())) or "(none yet)"
        instructions = self.schedule_prompt.replace("@JOBS@", listed).replace("@TOOLS@", ", ".join(scheduling.TOOLS))
        user = _block("OWNER MESSAGE", text, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.settings.local_model, instructions, user)
            found["local"] = (scheduling.parse_schedule_reading(strict_object(answer, scheduling.SCHEDULE_KEYS)) if answer is not None else None,
                              self.gateway.chat_answered())

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.gateway.respond(instructions, user, intake_id=intake_id, purpose="schedule")
        frontier = scheduling.parse_schedule_reading(strict_object(answer, scheduling.SCHEDULE_KEYS)) if answer is not None else None
        thread.join(self.settings.model_seconds + 5)
        local, by = found.get("local", (None, ""))
        return local, frontier, self.gateway.second_reading(by)

    def schedule_pass(self, job: Job, text: str, title: str) -> dict:
        feed = self.broker.feed()
        if feed is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot see the list of jobs right now.")
        jobs = scheduling.jobs_of(feed)
        local, frontier, second = self.read_schedule(text, jobs, job.intake_id)
        if not second and (frontier is not None or self.plans_out(job)):
            # One reading, or no frontier answer while a plan is used up or on a pass of a message that waited: it waits (again).
            return self.wait_for_plan(job, title, purpose="schedule")
        if frontier is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I could not read the job clearly enough.")
        if not scheduling.agree(local, frontier):
            return self._finish(job, "kept", "I kept that, but nothing was drafted: my two readings of the job disagree on what it does, when it runs, "
                                             "what it reads or what it may file. Say it once more, plainly.")
        asked = scheduling.change_question(frontier, jobs, channelasks.own_words(text), str(feed.get("timezone") or "UTC"))
        if asked:
            return self._finish(job, "noted", asked)
        why = scheduling.refusal(frontier, jobs)
        if why:
            return self._finish(job, "noted", f"Noted, but nothing was drafted: {why}.")
        quote = text.strip()[:MAX_QUOTE]
        return self.draft(job, scheduling.edit_of(frontier), jobs, feed, quote, "asked")

    def schedule_action(self, job: Job, action: dict) -> dict:
        """The command line's job request (scheduling.py `action_of`), sent
        as the owner's direction: drafted like a job VECTOR read, for the
        owner's yes to its card, only when the store's record says an owner
        wrote it by their own hand (never their VECTOR, their ghost or
        VECTOR's account, never in a channel). Nothing merges here: the
        tick opens the pull request and merges it on the owner's answer."""
        if job.provenance != "owner_direction" or job.proposer != "owner" or job.in_channel:
            return self._finish(job, "noted", "Noted, but nothing was drafted: a job from the command line is drafted only when an owner sends it "
                                              "themselves.")
        feed = self.broker.feed()
        if feed is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot see the list of jobs right now.")
        jobs = scheduling.jobs_of(feed)
        edit, why = scheduling.action_edit(action, self.settings.business, jobs)
        if edit is None:
            return self._finish(job, "noted", f"Noted, but nothing was drafted: {why}.")
        quote = one_line(f"{action['title']}: {action['does']} ({action['when']})", MAX_QUOTE)
        return self.draft(job, edit, jobs, feed, quote, "asked")

    def draft(self, job: Job, edit: dict, jobs: dict, feed: dict, quote: str, because: str) -> dict:
        """The start request for a job's draft. The tick turns it into a pull
        request in the control repository and never merges it without the
        owner's yes; this only leaves the request and says so."""
        control = str(feed.get("control_repo") or "")
        repo = control.split("/")[-1]
        if not _REPO_RE.fullmatch(repo or "-") or repo in (".", ".."):
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot tell which repository holds the jobs.")
        zone = str(feed.get("timezone") or "UTC")
        preview = scheduling.preview_of(edit, jobs, self.settings.business, zone, because)
        title = one_line(f"Schedule {edit['action']}: {edit['id']}", MAX_TITLE)
        request = {
            "request_id": self.request_id(job), "business": self.settings.business, "kind": scheduling.SCHEDULE_KIND, "repo": repo, "title": title,
            "body": json.dumps(edit, ensure_ascii=True, separators=(",", ":"), sort_keys=True), "paths": [f"schedules/{edit['id']}.md"], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote or title},
            "agreement": "agreed", "decided_at": utc(self.clock()),
        }
        taken = self._leave(job, request)
        if taken == "uncertain":
            return self.wait_for_plan(job, title, resend=True)
        if taken == "log_full":
            # A waiting message's request not written down first is not sent (`_leave`): it stays waiting, never ends unsent.
            return self.wait_for_plan(job, title, failed=True)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take the draft ({taken.replace('_', ' ')}), so nothing was drafted.",
                                request_id=request["request_id"], title=title)
        self._titles[request["request_id"]] = preview["title"]
        with self._results_lock:
            self._drafts[request["request_id"]] = {"preview": preview, "control": control}
        return self._finish(job, "proposing", scheduling.line_of(preview, zone), request_id=request["request_id"], repo=repo,
                            kind=scheduling.SCHEDULE_KIND, agreement="agreed", paths=request["paths"], title=title, quote=request["source"]["quote"],
                            size=1, schedule=preview, control=control)

    # -- goals (goaling.py) -----------------------------------------------
    def read_goals(self, text: str, goals: dict, intake_id: str = "") -> tuple:
        """The two readings of a change to the goals, each None if not had,
        and whether the frontier's is a second reading (`read`)."""
        tag = secrets.token_hex(8)
        instructions = (self.goals_prompt.replace("@GOALS@", goaling.listing(goals)).replace("@STATUS@", goals["status"] or "unknown")
                        .replace("@QUARTER@", goals["quarter"] or "unknown"))
        user = _block("OWNER MESSAGE", text, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.settings.local_model, instructions, user)
            found["local"] = (goaling.parse_goal_reading(strict_object(answer, goaling.GOAL_KEYS), goals) if answer is not None else None,
                              self.gateway.chat_answered())

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.gateway.respond(instructions, user, intake_id=intake_id, purpose="goals")
        frontier = goaling.parse_goal_reading(strict_object(answer, goaling.GOAL_KEYS), goals) if answer is not None else None
        thread.join(self.settings.model_seconds + 5)
        local, by = found.get("local", (None, ""))
        return local, frontier, self.gateway.second_reading(by)

    def goals_pass(self, job: Job, text: str) -> dict:
        """A change to the goals (docs/goals.md): both readings must agree on
        the change, then it is drafted for the owner's yes. Only his own
        words draft it (the tick refuses any other provenance)."""
        feed = self.broker.feed()
        goals = goaling.goals_of(feed)
        if feed is None or goals is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot see the goals right now.")
        local, frontier, second = self.read_goals(text, goals, job.intake_id)
        if not second and (frontier is not None or self.plans_out(job)):
            # One reading, or no frontier answer while a plan is used up or on a pass of a message that waited: it waits (again).
            return self.wait_for_plan(job, "a change to the goals", purpose="goals")
        if frontier is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I could not read the change to the goals clearly enough.")
        if not goaling.agree(local, frontier):
            return self._finish(job, "kept", "I kept that, but nothing was drafted: my two readings of the change to the goals disagree. Say it once "
                                             "more, plainly, with the item's id if it is there already.")
        control = str(feed.get("control_repo") or "")
        repo = control.split("/")[-1]
        if not _REPO_RE.fullmatch(repo or "-") or repo in (".", ".."):
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot tell which repository holds the goals.")
        edit = goaling.edit_of(frontier)
        summary = goaling.summary(edit, goals)
        title = one_line(f"Goals: {summary}", MAX_TITLE)
        request = {
            "request_id": self.request_id(job), "business": self.settings.business, "kind": goaling.GOALS_KIND, "repo": repo,
            "title": title if len(title) >= MIN_TITLE else "Goals: a change",
            "body": json.dumps(edit, ensure_ascii=True, separators=(",", ":"), sort_keys=True), "paths": [goaling.GOALS_PATH], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": text.strip()[:MAX_QUOTE] or title},
            "agreement": "agreed", "decided_at": utc(self.clock()),
        }
        taken = self._leave(job, request)
        if taken == "uncertain":
            return self.wait_for_plan(job, title, resend=True)
        if taken == "log_full":
            # A waiting message's request not written down first is not sent (`_leave`): it stays waiting, never ends unsent.
            return self.wait_for_plan(job, title, failed=True)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take the draft ({taken.replace('_', ' ')}), so nothing was drafted.",
                                request_id=request["request_id"], title=title)
        preview = {"kind": "goals", "summary": summary, "company": self.settings.business}
        self._titles[request["request_id"]] = f"the goals: {summary}"
        with self._results_lock:
            self._drafts[request["request_id"]] = {"preview": preview, "control": control}
        return self._finish(job, "proposing", goaling.line_of(edit, goals, self.settings.business), request_id=request["request_id"], repo=repo,
                            kind=goaling.GOALS_KIND, agreement="agreed", paths=request["paths"], title=request["title"], quote=request["source"]["quote"],
                            size=1, schedule=preview, control=control)

    def _draft_of(self, request_id: str) -> dict | None:
        found = self._drafts.get(request_id)
        if found:
            return found
        try:
            with open(self.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    if request_id not in line:
                        continue
                    entry = json.loads(line)
                    if entry.get("event") == "outcome" and entry.get("request_id") == request_id and isinstance(entry.get("schedule"), dict):
                        found = {"preview": entry["schedule"], "control": entry.get("control") or ""}
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return found

    def open_card(self, result: dict) -> None:
        """The tick drafted a job's pull request: ask the owner's yes, once,
        as a request in the session store with the job's preview."""
        request_id, number = result.get("request_id"), result.get("issue")
        if not isinstance(request_id, str) or not isinstance(number, int) or isinstance(number, bool) or number < 1 or not self.sessions.enabled:
            return
        if request_id in self._carded:
            return
        draft = self._draft_of(request_id)
        if draft is None:
            self.log.say(event="schedule_card", result="no_draft")
            return
        control = draft["control"]
        pr = {"repo": result.get("repo") or control.split("/")[-1], "number": number,
              "url": f"https://github.com/{control}/pull/{number}" if re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", control or "") else None}
        if draft["preview"].get("kind") == "goals":
            event = goaling.card_event(self.settings.business, request_id, draft["preview"], pr, utc(self.clock()),
                                       utc(self.clock() + goaling.CARD_DAYS * 86400))
        else:
            event = scheduling.card_event(self.settings.business, request_id, draft["preview"], pr, self.clock())
        self.sessions.record([event])
        self._carded.add(request_id)
        self.log.append(event="schedule_card", time=utc(self.clock()), request_id=request_id, pr=number)
        self.log.say(event="schedule_card", result="asked", pr=number)

    def draft_tune(self, schedule_id: str, notes: list, feedback_ids: list) -> bool:
        """Repeated feedback on a job: its tune, drafted for the owner's yes."""
        feed = self.broker.feed()
        if feed is None:
            return False
        jobs = scheduling.jobs_of(feed)
        if schedule_id not in jobs:
            return False
        digest = hashlib.sha256(("|".join(sorted(feedback_ids)) or schedule_id).encode()).hexdigest()
        job = Job(digest[:32], " / ".join(notes), "owner_direction", "feedback", f"feedback:{schedule_id}:{digest[:16]}", utc(self.clock()))
        self.log.append(event="intake", time=utc(self.clock()), intake_id=job.intake_id, channel="feedback", ref=job.ref, provenance=job.provenance,
                        received_at=job.received_at, text=job.text)
        answer = self.draft(job, scheduling.tune_edit(schedule_id, notes), jobs, feed, one_line(notes[0], MAX_QUOTE), "feedback")
        return answer.get("outcome") == "proposing"

    def ticket(self, job: Job, local: dict | None, frontier: dict) -> dict:
        """"File a ticket for X, assign it to Y" (docs/lead.md, "Tickets"): a
        request of kind `ticket`, with `target: tracker`, for the tick to file
        in the company's tracker by policy.yml's `tracker_items`. Never a
        start. Both readings must agree it is a ticket, on its title
        (`titles_agree`) and on its assignee; a split files nothing and the
        owner is told so. The quote must be his exact words."""
        text = job.text
        title = one_line(redact(frontier["title"] or ""), MAX_TITLE)
        if len(title) < MIN_TITLE:
            title = one_line(f"Ticket: {title}", MAX_TITLE)
        if local is None or not (local["intent"] == frontier["intent"] == "request" and local["kind"] == frontier["kind"] == TICKET_KIND):
            return self._finish(job, "kept", channelasks.how_to_decide(text) or
                                f"I kept that, but nothing is filed yet: I could not tell for sure that you want a ticket. "
                                             f"Is it (1) a ticket titled \"{title}\" (and whose is it?), or (2) work to start (in which repository?)",
                                kind=TICKET_KIND)
        if not titles_agree(local["title"], frontier["title"]) or (local["assignee"] or "").casefold() != (frontier["assignee"] or "").casefold():
            return self._finish(job, "kept", channelasks.how_to_decide(text) or ticket_question(local, frontier), kind=TICKET_KIND)
        quote = next((reading["quote"] for reading in (frontier, local) if reading["quote"] and reading["quote"] in text), None)
        if quote is None:
            return self._finish(job, "dropped", f"I kept that, but I could not tie it to your exact words, so nothing was filed: {title}.")
        assignee = frontier["assignee"] or ""
        done = one_line(redact(frontier["done"] or ""), 300)
        request = {
            "request_id": self.request_id(job), "business": self.settings.business, "kind": TICKET_KIND, "repo": "", "title": title,
            "body": f"Done when: {done}" if done else title, "paths": [], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote[:MAX_QUOTE]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "tracker", "assignee": assignee,
        }
        taken = self._leave(job, request)
        if taken == "uncertain":
            return self.wait_for_plan(job, title, resend=True)
        if taken == "log_full":
            # A waiting message's request not written down first is not sent (`_leave`): it stays waiting, never ends unsent.
            return self.wait_for_plan(job, title, failed=True)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so nothing was filed: {title}.",
                                request_id=request["request_id"], title=title, kind=TICKET_KIND)
        self._titles[request["request_id"]] = title
        self._assignees[request["request_id"]] = assignee
        whose = f" for {assignee}" if assignee else ""
        return self._finish(job, "starting", f"Filing a ticket{whose} in the tracker within a tick: {title}.", request_id=request["request_id"],
                            kind=TICKET_KIND, title=title, assignee=assignee or None, quote=request["source"]["quote"])

    def order_pass(self, job: Job) -> dict | None:
        """"Take these first" (docs/lead.md): the named tickets' order, set through the session store, which checks that an owner
        wrote this message and named each of them. One answer says what came of each. None when the message asks for no order,
        names no ticket there is, or asks for something else too: that is then read as its own message, after what was done."""
        asked, job.order = channelasks.order(job.order), None       # carried out once, never again when a waiting message is read again
        if asked is None or not job.ref.startswith("direction:"):
            return None
        refs, order = asked["refs"][:channelasks.MAX_ORDERED], asked["order"]
        if job.proposer != "owner":
            names = ", ".join(refs)
            said = (f"Nothing changed for {names}, and nothing was filed: only an owner says which ticket goes first or waits, in their own message or "
                    "with This first or Not now on the ticket.")
        else:
            came: dict = {}
            for ref in refs:
                came.setdefault(self.desk.order(job.ref.split(":", 1)[1], ref), []).append(ref)
            if set(came) == {"unknown"}:
                return None
            words = {"done": "Going first now" if order == "this-first" else "Waiting until you say otherwise", "present": "Already so",
                     "unknown": "Not in this company's tracker"}
            said = " ".join(f"{words.get(what) or 'Not changed'}: {', '.join(names)}{'' if what in words else ' (' + what + ')'}." for what, names in came.items())
            if "done" in came or "present" in came:
                said += (" Every check still holds before a ghost starts one." if order == "this-first" else " Work already running goes on.")
            if len(asked["refs"]) > len(refs):
                said += f" I take {len(refs)} at a time: send the other {len(asked['refs']) - len(refs)} again."
        if asked["told"]:
            said += " I read the rest of the message as background."
        if asked["rest"]:
            job.said, job.text = said, asked["rest"]
            return None
        return self._finish(job, "noted", said)

    def proposal(self, job: Job, fields: dict) -> dict:
        """A structured proposal (channelasks.py): an item for the company's
        tracker with the proposal's own title, why, done-when and size, by
        provenance `channel_proposal`, which the tick files as a proposal and
        never starts (agentlib/policy.py `check_ticket`)."""
        title = one_line(redact(fields["title"]), MAX_TITLE)
        if len(title) < MIN_TITLE:
            title = one_line(f"Proposal: {title}", MAX_TITLE)
        request = {
            "request_id": self.new_id(), "business": self.settings.business, "kind": TICKET_KIND, "repo": "", "title": title,
            "body": redact(channelasks.body(fields))[:MAX_BODY], "paths": [], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": channelasks.provenance(job.proposer), "quote": title},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "tracker", "assignee": "",
        }
        taken = self.broker.leave(request)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so the proposal is not filed yet: {title}.",
                                request_id=request["request_id"], title=title, kind=TICKET_KIND)
        self._titles[request["request_id"]] = title
        size = f" (size {fields['size']})" if fields["size"] else ""
        return self._finish(job, "proposing", f"Filing it as a proposal in the tracker within a tick: {title}{size}. Nothing starts on it until it is accepted.",
                            request_id=request["request_id"], kind=TICKET_KIND, title=title, quote=title,
                            # A tick from before `carried` refuses the word: it is filed again as anyone's proposal, never lost.
                            refile=request if job.proposer == "carried" else None)

    def work_request(self, job: Job, asked: dict) -> dict:
        """BRODEC's Make work (workrequest.py; docs/lead.md, "Work from a
        conversation"): one ticket for the company's tracker from the picked
        messages and the note. The frontier model writes the title and the
        person-facing sentences (code writes them when it does not answer);
        code lays out the ticket, with the quoted messages and the origin at
        the bottom. The owner's own (`owner_verified`) is his ask, filed by
        `tracker_items` like "file a ticket for X", and goes to a ghost the
        way his asks do; anyone else's is a proposal (`channel_proposal`),
        which waits for a yes. The answer carries the card VECTOR posts in
        the request's thread; each later step follows there."""
        settings = self.settings
        if not workrequest.company_ok(asked["company"], settings.business):
            named = one_line(asked["company"], 60)
            return self._finish(job, "kept", f"This work request names {named}, but this conversation is with {settings.business}'s lead, so "
                                             f"nothing was filed. Switch with /company {named} and send it again.", kind=TICKET_KIND)
        repos = self.repos()
        note, messages = workrequest.model_input(asked)
        tag = secrets.token_hex(8)
        user = (_block("FOUNDER'S NOTE", redact(note), tag) + _block("PICKED MESSAGES", redact(messages), tag)
                + _block("REPOSITORIES", ", ".join(repos or ()) or "(not available: answer null)", tag) + "\nNow answer with the one JSON object.\n")
        answer = self.gateway.respond(self.ruled(self.work_request_prompt), user, intake_id=job.intake_id, purpose="work-request")
        draft = workrequest.parse_draft(strict_object(answer, workrequest.DRAFT_KEYS), repos) if answer is not None else None
        drafted, draft = draft is not None, draft or workrequest.fallback_draft(asked)
        owner = job.provenance == "owner_verified"
        title = one_line(redact(draft["title"]), MAX_TITLE)
        day = (job.received_at if _TIME_RE.fullmatch(job.received_at or "") else utc(self.clock()))[:10]
        quote = one_line(redact(asked["note"]), MAX_QUOTE) or title
        request = {
            "request_id": self.new_id(), "business": settings.business, "kind": TICKET_KIND, "repo": "", "title": title,
            "body": redact(workrequest.ticket_body(draft, asked, owner, day))[:MAX_BODY], "paths": [], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance if owner else channelasks.CHANNEL_PROPOSAL, "quote": quote},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "tracker", "assignee": "",
        }
        origin = [[event, next((u for u in asked["permalinks"] if u.endswith("/" + event)), "")] for event in asked["event_ids"][:workrequest.MAX_MESSAGES]]
        taken = self.broker.leave(request)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so nothing was filed: {title}.",
                                request_id=request["request_id"], title=title, kind=TICKET_KIND)
        self._titles[request["request_id"]] = title
        card = workrequest.card(title, not owner, job.ref)
        line = card["text"] if drafted else card["text"] + " The ticket model did not answer, so the ticket says only what your note and the messages say."
        return self._finish(job, "starting" if owner else "proposing", line, request_id=request["request_id"], kind=TICKET_KIND, title=title,
                            quote=quote, origin=origin, via=asked["via"], card=dict(card, text=line), refile=request if owner else None)

    def _registered_keys(self) -> tuple | None:
        """The public keys of the machines this company's owners registered (the session store, `GET /v1/handoff-keys`);
        () with no store, None when the store gave no sound answer."""
        if not self.settings.sessions_url:
            return ()
        token = read_secret(self.settings.sessions_token_file)
        if not token:
            return None
        request = urllib.request.Request(f"{self.settings.sessions_url}/v1/handoff-keys", headers={"Authorization": f"Bearer {token}", "User-Agent": "agent-lead"})
        try:
            with _open(request, 10) as response:
                keys = json.loads(response.read(64 * 1024).decode("utf-8")).get("keys")
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, AttributeError) as error:
            self.log.say(event="handoff", result="no_registered_keys", why=type(error).__name__)
            return None
        return tuple(keys) if handoff.keys_ok(keys) else None

    def hand_off(self, job: Job) -> dict:
        """HAND TO GHOSTS (handoff.py; docs/lead.md, "A ghost session handed
        to the fleet"): one ticket for the company's tracker from a live
        ghost session's signed hand-off. Only the owner's own turn, a key his
        settings pin or an owner registered from that machine, and a
        signature that checks out file anything. The
        request's id is the hand-off's, so the same hand-off sent again files
        nothing new. The brief and the history are data: the model reads them
        between marker lines and writes only the title and the sentences;
        code lays out the ticket. The answer carries the card for the
        hand-off's thread, where the tracker's link follows."""
        settings = self.settings
        if job.provenance != "owner_verified":
            return self._finish(job, "kept", "Only the owner's own devices hand a ghost session to the fleet, so nothing was filed.", kind=TICKET_KIND)
        payload, why, key_print = handoff.read(job.handoff, settings.handoff_keys, settings.business, self.clock())
        registered = ()
        if why == "not_pinned":
            # A machine an owner registered from that machine, signed in themselves (docs/sessions.md, "Your own
            # computers"): read now, so a key registered or removed counts at once. No answer is no key.
            registered = self._registered_keys()
            payload, why, key_print = handoff.read(job.handoff, registered or (), settings.business, self.clock())
        if payload is None:
            self.log.say(event="handoff", result="refused", why=why, key=key_print or None)
            pin = ""
            if why == "not_pinned":
                pin = (" The list of machines an owner registered could not be read just now; hand it over again in a little while."
                       if registered is None else
                       f" To file hand-offs from that machine, run `ghost handoff key --register` there, or pin its key ({key_print}) in this "
                       "company's lead settings (handoff_keys).")
            return self._finish(job, "kept", f"Nothing was filed for that hand-off: {handoff.WHY[why]}.{pin} The session on the machine "
                                             "was not handed over; it can carry on there.", kind=TICKET_KIND, handoff_refused=why)
        request_id = handoff.request_id(settings.business, payload["id"])
        with self._follow_lock:
            followed = self._follows.get(request_id)
        if followed is not None:
            return self._finish(job, "noted", f"Already handed to the fleet: {followed['title']}. Its steps are posted in the first hand-off's thread.",
                                handoff=payload["id"])
        repos = self.repos()
        brief, history = handoff.model_input(payload)
        tag = secrets.token_hex(8)
        user = (_block("SESSION BRIEF", redact(brief), tag) + _block("SESSION HISTORY", redact(history), tag)
                + _block("REPOSITORIES", ", ".join(repos or ()) or "(not available: answer null)", tag) + "\nNow answer with the one JSON object.\n")
        answer = self.gateway.respond(self.ruled(self.handoff_prompt), user, intake_id=job.intake_id, purpose="handoff")
        draft = workrequest.parse_draft(strict_object(answer, workrequest.DRAFT_KEYS), repos) if answer is not None else None
        drafted, draft = draft is not None, draft or handoff.fallback_draft(payload)
        title = one_line(redact(draft["title"]), MAX_TITLE)
        day = payload["made_at"][:10]
        quote = one_line(redact(payload["brief"]["goal"] or payload["title"]), MAX_QUOTE) or title
        request = {
            "request_id": request_id, "business": settings.business, "kind": TICKET_KIND, "repo": "", "title": title,
            "body": redact(handoff.ticket_body(draft, payload, key_print, day))[:MAX_BODY], "paths": [], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "tracker", "assignee": "",
        }
        taken = self.broker.leave(request)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so nothing was filed: {title}. "
                                             "The session on the machine can carry on there.", title=title, kind=TICKET_KIND, handoff=payload["id"])
        self._titles[request_id] = title
        self.log.say(event="handoff", result=taken, request_id=request_id, handoff=payload["id"], key=key_print)
        card = handoff.card(title, job.ref)
        line = card["text"] if drafted else card["text"] + " The ticket model did not answer, so the ticket says only what the session's brief says."
        return self._finish(job, "starting", line, request_id=request_id, kind=TICKET_KIND, title=title, quote=quote,
                            card=dict(card, text=line), refile=request, handoff=payload["id"], session=payload["session"])

    # -- the steps, back in the thread ----------------------------------------
    def follow(self, job: Job, request_id: str, title: str, proposal: bool, refile: dict | None = None) -> None:
        """Follow what the owner asked for in his chat: each step (filed,
        started, pull request, merged, live; or not filed, stopped) becomes
        one update for the bridge to post in the thread of his message."""
        # `owner`: asked by a founder in their own chat, so recited to the founders alone (ledger.py, "the recitation").
        owner = ledger_mod.private_turn(job, OWNER_PROVENANCE, _MATRIX_EVENT_RE)
        entry = {"request_id": request_id, "ref": job.ref, "room": job.room if _MATRIX_ROOM_RE.fullmatch(job.room or "") else "",
                 "title": title, "proposal": proposal, "at": self.clock(), "steps": set(), "tracker_ref": "", "repo": "", "issue": 0,
                 "refile": refile, "ends": True, "owner": owner}
        with self._follow_lock:
            self._follows[request_id] = entry
        if self._channel_of(entry):
            # One answer is owed there, not the work's every step: no promise on the ledger.
            self.log.append(event="follow", time=utc(self.clock()), request_id=request_id, ref=entry["ref"], title=title, proposal=proposal, ends=True,
                            **({"refile": refile} if refile else {}))
            return
        # Following it to its end is a promise: on the ledger now, not when a
        # memory pass gets to it. One per message, whatever it is refiled as.
        try:
            ident = self.ledger.promise(title, source=job.ref, request_id=request_id, audience=ledger_mod.OWNER if owner else "")
            self.log.say(event="ledger", result="opened", id=ident)
        except (OSError, ledger_mod.LedgerError) as error:
            self.log.say(event="ledger", result="failed", reason=type(error).__name__)
        self.log.append(event="follow", time=utc(self.clock()), request_id=request_id, ref=entry["ref"], room=entry["room"] or None, title=title,
                        proposal=proposal, ends=True, **({"refile": refile} if refile else {}), **({"owner": True} if owner else {}))

    @staticmethod
    def _channel_of(entry: dict) -> str:
        """The message in a channel this request came from, or ''."""
        found = _DIRECTION_REF_RE.fullmatch(entry["ref"])
        return found.group(1) if found else ""

    def say_in_thread(self, ref: str, room: str, request_id: str, step: str, text: str, did: dict | None = None) -> bool:
        """One more line in the thread a message came in: its channel, or the
        owner's chat (`GET /v1/updates`). False when it must be tried again."""
        text = one_line(text, 1200)
        found = _DIRECTION_REF_RE.fullmatch(ref)
        if found:
            status = self.desk.answer(found.group(1), f"lead-{found.group(1)[4:]}-{step}", text, did or {"kind": "answer"})
            return 0 < status < 500 and status not in (401, 403, 429)
        if _MATRIX_ROOM_RE.fullmatch(room or "") and _MATRIX_EVENT_RE.fullmatch(ref):
            with self._follow_lock:
                self._update_seq += 1
                update = {"seq": self._update_seq, "request_id": request_id, "thread_root": ref, "room": room, "step": step, "text": one_line(text, 600),
                          "link": None, "at": utc(self.clock())}
                self._updates.append(update)
                del self._updates[:-MAX_UPDATES_KEPT]
            self.log.append(event="room_update", time=update["at"], **{k: v for k, v in update.items() if k != "at"})
        return True

    def _answer_channel(self, entry: dict, direction_id: str, step: str, facts: dict) -> None:
        """How a request from a channel ended, or why it waits, as one more
        answer to the message it came in. The store takes each once (its
        key); one it did not take is told again a minute later."""
        text = one_line(workrequest.step_words(step, entry["title"], facts), 1200)
        did = {"kind": "ticket", "ref": facts.get("ref") or f"lead:{entry['request_id']}", "title": entry["title"]} if step not in ("not_filed", "waiting") else {"kind": "answer"}
        status = self.desk.answer(direction_id, f"lead-{direction_id[4:]}-{step}", text, did)
        if status not in (200, 404):
            return
        with self._follow_lock:
            entry["steps"].add(step)
        self.log.append(event="channel_update", time=utc(self.clock()), request_id=entry["request_id"], step=step, text=text)
        self.log.say(event="direction", result="ended" if step != "waiting" else "waiting", step=step, stored=status == 200)

    def _post(self, entry: dict, step: str, facts: dict) -> None:
        """One step, once: in the channel it was asked in (its ending
        alone), or as an update for the thread (`/v1/updates`)."""
        direction_id = self._channel_of(entry)
        if direction_id:
            with self._follow_lock:
                if entry.get("owed") or step in entry["steps"] or step not in workrequest.ENDINGS + ("waiting",) or set(workrequest.ENDINGS) & entry["steps"]:
                    return
                if step != "waiting":
                    entry["owed"] = [step, facts]      # kept until the store took it (`follow_feed_once`)
            self._answer_channel(entry, direction_id, step, facts)
            return
        text = one_line(workrequest.step_words(step, entry["title"], facts), 600)
        with self._follow_lock:
            # The results' and the feed's threads may both see a step: it is posted once.
            if step in entry["steps"]:
                return
            entry["steps"].add(step)
            self._update_seq += 1
            update = {"seq": self._update_seq, "request_id": entry["request_id"], "thread_root": entry["ref"], "room": entry["room"] or None,
                      "step": step, "text": text, "link": facts.get("link") or None, "at": utc(self.clock())}
            self._updates.append(update)
            del self._updates[:-MAX_UPDATES_KEPT]
        self.log.append(event="room_update", time=update["at"], **{k: v for k, v in update.items() if k != "at"},
                        tracker_ref=entry["tracker_ref"] or None, repo=entry["repo"] or None, issue=entry["issue"] or None)
        if step in workrequest.FINAL_STEPS:
            self._settle(entry, step, text, facts)

    def _settle(self, entry: dict, step: str, text: str, facts: dict) -> None:
        """A followed request's last step closes its promise, by code, with
        the step and its link as the evidence: kept when it went live,
        dropped when it was not filed."""
        record = self.ledger.open_for(source=entry["ref"]) or self.ledger.open_for(request_id=entry["request_id"])
        if record is None:
            return
        evidence = f"{step}: {text}" + (f" {facts['link']}" if facts.get("link") else "")
        try:
            self.ledger.close(record["id"], evidence, state=ledger_mod.KEPT if step == "live" else ledger_mod.DROPPED)
            self.log.say(event="ledger", result="closed", id=record["id"], step=step)
        except (OSError, ledger_mod.LedgerError) as error:
            self.log.say(event="ledger", result="failed", reason=type(error).__name__)

    def recite(self, job: Job) -> dict | None:
        """The recitation for this reply (ledger.py, "the recitation"), or
        None when the bridge did not ask for it (`recite`) or the turn is not
        a founder's own in their private chat. Read
        from the records here, after any promise this turn made: the ledger's
        open promises made to the founders, the ghosts running in the status
        feed, the founders' requests still followed. A failure to build it
        is said in the log and leaves the reply without it."""
        if not job.recite or not ledger_mod.private_turn(job, OWNER_PROVENANCE, _MATRIX_EVENT_RE):
            return None
        try:
            promises = [r for r in self.ledger.open_records() if r.get("audience") == ledger_mod.OWNER]
            feed = self._recited_feed()
            with self._follow_lock:
                followed = sorted((e for e in self._follows.values() if e.get("owner") and not self._channel_of(e)
                                   and not set(workrequest.FINAL_STEPS) & e["steps"]), key=lambda e: e["at"])
            requests = []
            for entry in followed:
                record = self.ledger.open_for(source=entry["ref"]) or self.ledger.open_for(request_id=entry["request_id"])
                # Stopped for a person now, by the feed's `needs_person[]` (workrequest.py `feed_steps`); None: it was not read.
                stopped = None if feed is None else "stuck" in dict(workrequest.feed_steps(feed, entry["tracker_ref"], entry["repo"], entry["issue"]))
                requests.append({"promise": record["id"] if record and record.get("audience") == ledger_mod.OWNER else "", "title": entry["title"],
                                 "step": ledger_mod.step_of(entry, stopped), "tracker_ref": entry["tracker_ref"] or ""})
            return ledger_mod.recitation(promises, None if feed is None else ledger_mod.running(feed), requests, redact=redact, now=self.clock(),
                                         feed=feed)
        except Exception as error:  # noqa: BLE001  (the reply must not be lost for want of its recitation)
            self.log.say(event="recitation", result="error", reason=type(error).__name__)
            return None

    def _recited_feed(self) -> dict | None:
        """The status feed for the recitation: read at most once a
        RECITE_FEED_SECONDS, with a short wait, so a slow broker does not
        hold the founder's reply. None when it cannot be read."""
        now = time.monotonic()
        at, feed = self._recite_feed
        if feed is None or now - at > RECITE_FEED_SECONDS:
            feed = self.broker.feed(seconds=RECITE_FEED_WAIT)
            self._recite_feed = (now, feed)
        return feed

    def promises(self) -> dict:
        """The open promises and the turn's recap, as the ledger renders them."""
        return {"schema": 1, "open": [{k: r[k] for k in ("id", "what", "due", "opened_at")} for r in self.ledger.open_records()],
                "recap": self.ledger.recap()}

    def follow_result(self, result: dict) -> None:
        """The tick's outcome of a followed request: filed (with the item's
        reference and link), a start or a proposal (with its issue), or not
        filed. An owner's work request his company does not file as his ask
        is filed as a proposal instead."""
        with self._follow_lock:
            entry = self._follows.get(result.get("request_id"))
        if entry is None:
            return
        outcome, rule = result.get("outcome"), one_line(str(result.get("rule") or ""), 60)
        if outcome == "filed" and isinstance(result.get("ref"), str) and workrequest.REF_RE.fullmatch(result["ref"]):
            entry["tracker_ref"] = result["ref"]
            entry["named"] = entry.get("named") or rule == workrequest.JOINED
            if self._feed_cache is None:
                self._feed_cache = self.broker.feed()
            self._post(entry, "joined" if rule == workrequest.JOINED else "filed",
                       {"ref": result["ref"], "link": workrequest.link_for(self._feed_cache, result["ref"])})
        elif outcome in ("start", "propose"):
            if result.get("repo") and isinstance(result.get("issue"), int) and result["issue"]:
                entry["repo"], entry["issue"] = result["repo"], result["issue"]
            facts = {"repo": entry["repo"], "issue": entry["issue"]}
            self._post(entry, "proposed" if outcome == "propose" else "started", facts)
        elif outcome in ("never", "expired"):
            refile = entry.get("refile")
            if refile and outcome == "never" and rule in REFILE_RULES:
                if {"refiled", "not_filed"} & entry["steps"]:
                    # Filed again already, or said to be at its end: a lead that starts over reads the broker's
                    # kept results from the first one, and this is an old one.
                    return
                again = dict(refile, request_id=refiled_id(entry["request_id"]), decided_at=utc(self.clock()),
                             source=dict(refile["source"], provenance=channelasks.CHANNEL_PROPOSAL))
                if self.broker.leave(again) in ("queued", "known"):
                    # Followed, and on the log, before it is said: a stop in between says it again, never loses what comes of it.
                    with self._follow_lock:
                        self._follows[again["request_id"]] = dict(entry, request_id=again["request_id"], proposal=True, refile=None, steps=set(), owed=None,
                                                                  at=self.clock())
                    self.log.append(event="follow", time=utc(self.clock()), request_id=again["request_id"], ref=entry["ref"],
                                    room=entry["room"] or None, title=entry["title"], proposal=True, ends=entry.get("ends") is True,
                                    **({"owner": True} if entry.get("owner") else {}))
                    self._post(entry, "refiled", {"rule": rule})
                    entry["steps"].add("not_filed")
                    return
            self._post(entry, "not_filed", {"rule": rule if outcome == "never" else "never decided"})

    def follow_feed(self, stop: threading.Event) -> None:
        """While anything is followed, the status feed once a minute: each
        new step of the work its items and issues became, in order."""
        while not stop.wait(FEED_FOLLOW_SECONDS):
            self.follow_feed_once()
            self.trials.compare()

    def name_tickets(self) -> int:
        """Tells the session store which ticket each ask became, once each, so the store knows when the ask is over:
        it ends as its ticket does (docs/sessions.md, "What is over"). Until 2026-12-23 only a ticket with a copy at
        GitHub was tied to its ask: one taken back before that was followed for a week, 224 of them in the sandbox.
        Those of the last FOLLOW_SECONDS are named after a restart too. One that joined another's open ticket is over for its
        thread already and not named; one filed again as a proposal is the first ask's, whose session the store has."""
        with self._follow_lock:
            first = {refiled_id(r): r for r, e in self._follows.items() if e.get("refile")}
            owed = [e for e in self._follows.values() if e["tracker_ref"] and not e.get("named") and "joined" not in e["steps"]][:MAX_NAMED]
        now = utc(self.clock())
        events = []
        for entry in owed:      # (keyed as an intake's own events are: a store from before this takes it too, whichever of the two is pinned first)
            asked = first.get(entry["request_id"], entry["request_id"])
            events.append({"type": "ref.added", "session": {"anchor": f"lead:{asked}", "kind": "fleet_task", "origin": "owner"}, "occurred_at": now,
                           "actor": {"kind": "lead", "id": f"lead-{self.settings.business}"}, "source": {"adapter": "lead", "key": f"intake/ticket/{asked}"},
                           "class": "index", "payload": {"provider": "lead", "native_kind": "ticket", "native_id": entry["tracker_ref"], "confidence": "exact"}})
        if not events or not self.sessions.record(events):
            return 0
        for entry in owed:
            entry["named"] = True
            self.log.append(event="ticket_named", time=now, request_id=entry["request_id"], tracker_ref=entry["tracker_ref"])
        return len(owed)

    def follow_feed_once(self) -> int:
        self.tell_read_again()
        self.take_back_repeats()
        self.name_tickets()
        now = self.clock()
        with self._follow_lock:
            for request_id in [r for r, e in self._follows.items() if now - e["at"] > FOLLOW_SECONDS]:
                del self._follows[request_id]
            active = [e for e in self._follows.values() if not set(workrequest.FINAL_STEPS) & e["steps"]
                      and not (self._channel_of(e) and set(workrequest.ENDINGS) & e["steps"])]
        if not active:
            return 0
        feed = self.broker.feed()
        self._unanswered(active, feed, now)
        if feed is None:
            return 0
        self._feed_cache = feed
        posted = 0
        for entry in active:
            if self._channel_of(entry) or not (entry["tracker_ref"] or (entry["repo"] and entry["issue"])):
                continue
            for step, facts in workrequest.feed_steps(feed, entry["tracker_ref"], entry["repo"], entry["issue"]):
                if step not in entry["steps"]:
                    self._post(entry, step, facts)
                    posted += 1
        return posted

    def _unanswered(self, active: list, feed: dict | None, now: float) -> None:
        """What was said to be filed "within a tick" and has no ending yet:
        an ending the store did not take is told again, one an hour old is
        told why it waits, and one nobody answered in a day ends."""
        for entry in active:
            if entry.get("owed"):
                self._answer_channel(entry, self._channel_of(entry), *entry["owed"])
            elif entry.get("ends") and not set(workrequest.ENDINGS) & entry["steps"]:
                if now - entry["at"] > NO_WORD_SECONDS:
                    self._post(entry, "not_filed", {"rule": "no word"})
                elif now - entry["at"] > STILL_WAITING_SECONDS and "waiting" not in entry["steps"]:
                    self._post(entry, "waiting", {"why": workrequest.why_waiting(feed, entry["request_id"], utc(entry["at"]))})

    def updates(self, after: int) -> dict:
        """The steps after `after`, oldest first, for the bridge to post. A
        cursor past the last one (a log that started over) reads from the start."""
        with self._follow_lock:
            if after > self._update_seq:
                after = 0
            found = [u for u in self._updates if u["seq"] > after][:MAX_UPDATES_SERVED]
            return {"schema": 1, "updates": found, "next": found[-1]["seq"] if found else max(after, 0)}

    def job_work(self, job: Job) -> dict | None:
        """A request for what a scheduled job does (channelasks.JOB_WORK):
        which job does it, when it runs and who can run it now. None when
        the company has no such job (the ticket path goes on)."""
        feed = self.broker.feed()
        found = channelasks.job_for(job.text, feed)
        if found is None:
            return None
        entry, does = found
        name, ident = one_line(entry.get("name") or entry["id"], 80), entry["id"]
        if entry.get("paused") is True:
            when = "It is paused now: an owner resumes it from its card, then it runs at its time."
        else:
            when_said = one_line(entry.get("when") or "", 60)
            runs = (scheduling.when_words(when_said, str((feed or {}).get("timezone") or "UTC")) if scheduling._WHEN.fullmatch(when_said)
                    else f"at {when_said}" if when_said else "at its time")
            when = f"It runs {runs}; an owner or the coordinator can run it now from its card (Run it again)."
        last = ""
        if entry.get("last_outcome") == "failed":
            last = f" Its last run failed ({one_line(entry.get('last_words') or 'no reason given', 120)}), so it may need fixing first."
        return self._finish(job, "answered", f"That is the job {name}'s work ({ident}): {does}. I'm not filing them one by one, which would file "
                                             f"them twice. {when}{last}", kind=TICKET_KIND, schedule_id=ident)

    def write_brief(self, text: str, reading: dict, title: str, repo: str, paths: list, size: int, intake_id: str = "",
                    *, rules: str) -> dict | None:
        tag = secrets.token_hex(8)
        read = json.dumps({"kind": reading["kind"], "repo": repo, "title": title, "paths": paths, "size": size}, ensure_ascii=True)
        user = _block("OWNER MESSAGE", text, tag) + _block("WHAT WAS READ FROM IT", read, tag) + "\nNow answer with the one JSON object.\n"
        answer = self.gateway.respond(self.ruled(self.brief_prompt, rules=rules), user, intake_id=intake_id, purpose="brief")
        return parse_brief(answer) if answer is not None else None

    @staticmethod
    def render(brief: dict, paths: list, size: int, request: str = "", memories=()) -> str:
        """The issue's brief, in six fixed parts. The boundaries and the
        size are this code's, from the readings; citations come from the
        checked feed, not the model. The tick neutralises it again and adds the footer."""
        def clean(value: str) -> str:
            return redact(value).strip()

        start = "\n".join([
            "## Goal", clean(brief["goal"]), "", f"Done when: {one_line(clean(brief['done']), 300)}", "",
            "## What is known", "",
        ])
        end = "\n\n" + "\n".join([
            "## Read first", "\n".join(f"- `{path}`" for path in brief["read"]) or "- (nothing named)", "",
            "## Boundaries", "This change may touch only: " + (", ".join(f"`{path}`" for path in paths) or "(nothing declared: a person decides)") + ".", "",
            "## Verify", "\n".join(f"Verify: {one_line(clean(line), 300)}" for line in brief["verify"]), "",
            "## Size", f"About {size} changed lines.",
        ])
        known = clean(brief["known"])
        room = MAX_BODY - len(start) - len(end)
        named = set(re.findall(r"[\w-]+", request))
        for entry in memories:
            if entry["id"] not in named and not (entry["unique_stem"] and entry["memory"] in named):
                continue
            citation = (f"Memory record {entry['id']} ({entry['memory']}): {entry['why']}"
                        f"\nApplicable owner preference: {entry['rule']}")
            combined = known + "\n\n" + citation if known else citation
            if len(combined) <= room and not _ISSUE_MARKUP.search(citation) and redact(citation) == citation:
                known = combined
        return (start + (known or "Nothing beyond the goal.") + end)[:MAX_BODY]


# ------------------------------------------------------------------ HTTP

_REASK_REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")


def parse_intake(body: bytes) -> dict | None:
    """What the bridge sends, strictly, or None."""
    if len(body) > MAX_INTAKE_BYTES:
        return None
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        return None
    if isinstance(data, dict) and set(data) == {"reask", "provenance", "channel", "ref", "received_at"}:
        # A `reask` request (docs/lead.md, "Asking again"): the tracker items
        # (`ticket 7`) whose question the lead writes again, its comment on the
        # item edited in place. A connector of the system's sends it, on the
        # same authenticated path as the bridge. No count of our own: a list
        # longer than one request's bytes (MAX_INTAKE_BYTES) goes as pages,
        # one request each, every one taken.
        refs = data["reask"]
        if not isinstance(refs, list) or not refs or not all(isinstance(r, str) and _REASK_REF_RE.fullmatch(r) for r in refs):
            return None
        for key, regex in (("provenance", _PROVENANCE_RE), ("channel", _CHANNEL_RE), ("ref", _REF_RE), ("received_at", _TIME_RE)):
            if not isinstance(data[key], str) or not regex.fullmatch(data[key]):
                return None
        return {**data, "reask": list(dict.fromkeys(refs))}
    # BRODEC's Make work: its `org.bromigos.work_request` content as the
    # bridge passed it (an object, read by workrequest.py), and the room.
    optional = {"work_request", "room", "handoff", "recite"}
    if not isinstance(data, dict) or not {"text", "provenance", "channel", "ref", "received_at"} <= set(data) \
            or set(data) - {"text", "provenance", "channel", "ref", "received_at"} - optional:
        return None
    if "work_request" in data and not isinstance(data["work_request"], dict):
        return None
    if "handoff" in data and (not isinstance(data["handoff"], dict) or "work_request" in data):
        return None
    if "recite" in data and not isinstance(data["recite"], bool):
        return None
    if "room" in data and not (isinstance(data["room"], str) and _MATRIX_ROOM_RE.fullmatch(data["room"])):
        return None
    text = data["text"]
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT_CHARS or not text.strip():
        return None
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    for key, regex in (("provenance", _PROVENANCE_RE), ("channel", _CHANNEL_RE), ("ref", _REF_RE), ("received_at", _TIME_RE)):
        if not isinstance(data[key], str) or not regex.fullmatch(data[key]):
            return None
    return {**data, "text": _CONTROL_RE.sub("", text)}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, lead: Lead, settings: Settings):
        super().__init__(address, Handler)
        self.lead, self.settings = lead, settings
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        """An error nobody caught in a request: one line with its class and
        its place in our code, never its message, its traceback or the
        caller's address (the base class prints all three)."""
        error = sys.exc_info()[1]
        self.lead.log.say(event="error", reason=type(error).__name__ if error is not None else "unknown", where=error_place(error))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    timeout = REQUEST_SECONDS
    server_version = "lead"
    sys_version = ""

    def _send(self, status: int, body: dict) -> None:
        payload = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"status": "ok"})
        found = re.fullmatch(r"/v1/updates\?after=([0-9]{1,12})", self.path)
        if found or self.path == "/v1/updates":
            # The steps of what the owner asked for, for the bridge to post in
            # each request's thread (docs/lead.md, "Work from a conversation"):
            # the bridge's own token, as for an intake.
            lead: Lead = self.server.lead
            expected = read_secret(self.server.settings.intake_token_file)
            match = _BEARER_RE.fullmatch(self.headers.get("Authorization") or "")
            if not expected or match is None or not hmac.compare_digest(match.group(1).encode(), expected.encode()):
                lead.log.say(event="updates", result="refused", reason="token")
                return self._send(403, {"error": "forbidden"})
            return self._send(200, lead.updates(int(found.group(1)) if found else 0))
        if self.path == "/v1/promises":
            # The open promises and the turn's recap (docs/lead.md, "The
            # commitments ledger"): the bridge's own token, as for an intake.
            lead = self.server.lead
            expected = read_secret(self.server.settings.intake_token_file)
            match = _BEARER_RE.fullmatch(self.headers.get("Authorization") or "")
            if not expected or match is None or not hmac.compare_digest(match.group(1).encode(), expected.encode()):
                lead.log.say(event="promises", result="refused", reason="token")
                return self._send(403, {"error": "forbidden"})
            return self._send(200, lead.promises())
        return self._send(404 if self.path != "/v1/intake" else 405, {"error": "not found" if self.path != "/v1/intake" else "method not allowed"})

    def do_POST(self):
        lead: Lead = self.server.lead
        if self.path == "/v1/route" and lead.router is not None:
            return self._route(lead)
        if self.path != "/v1/intake":
            return self._send(404 if self.path != "/healthz" else 405, {"error": "not found" if self.path != "/healthz" else "method not allowed"})
        expected = read_secret(self.server.settings.intake_token_file)
        match = _BEARER_RE.fullmatch(self.headers.get("Authorization") or "")
        if not expected or match is None or not hmac.compare_digest(match.group(1).encode(), expected.encode()):
            lead.log.say(event="intake", result="refused", reason="token")
            return self._send(403, {"error": "forbidden"})
        if "Transfer-Encoding" in self.headers:
            return self._send(400, {"error": "bad request"})
        length = self.headers.get("Content-Length") or ""
        if not re.fullmatch(r"[0-9]{1,6}", length):
            return self._send(400, {"error": "bad request"})
        if int(length) > MAX_INTAKE_BYTES:
            return self._send(413, {"error": "body too large"})
        data = parse_intake(self.rfile.read(int(length)))
        if data is None:
            lead.log.say(event="intake", result="refused", reason="shape")
            return self._send(400, {"error": "bad request"})
        return self._send(200, lead.intake(data))

    def _route(self, lead: "Lead"):
        """Which space a turn of the owner's thread is for (route.py; docs/lead.md,
        "Routing a turn"): the bridge's own token, as for an intake. Files nothing."""
        expected = read_secret(self.server.settings.intake_token_file)
        match = _BEARER_RE.fullmatch(self.headers.get("Authorization") or "")
        if not expected or match is None or not hmac.compare_digest(match.group(1).encode(), expected.encode()):
            lead.log.say(event="route", result="refused", reason="token")
            return self._send(403, {"error": "forbidden"})
        length = self.headers.get("Content-Length") or ""
        if "Transfer-Encoding" in self.headers or not re.fullmatch(r"[0-9]{1,6}", length):
            return self._send(400, {"error": "bad request"})
        if int(length) > route_mod.MAX_BODY_BYTES:
            return self._send(413, {"error": "body too large"})
        data = route_mod.parse_body(self.rfile.read(int(length)), sys.modules[__name__])
        if data is None:
            lead.log.say(event="route", result="refused", reason="shape")
            return self._send(400, {"error": "bad request"})
        return self._send(200, {"schema": 1, **lead.router.route(data["text"], data["spaces"], data["pinned"])})

    def log_message(self, *_args):
        pass


def build(settings_path: str, out=None) -> tuple:
    with open(settings_path, encoding="utf-8") as handle:
        settings = parse_settings(handle.read())
    log = Log(settings.log_path, settings.max_log_bytes, out)
    return settings, Lead(settings, Gateway(settings), Broker(settings), log)


def main() -> int:
    path = os.environ.get("LEAD_CONFIG", "/config/config.json")
    bind = os.environ.get("LEAD_BIND", "0.0.0.0")
    port = os.environ.get("LEAD_PORT", "8090")
    if not re.fullmatch(r"[0-9]{4,5}", port) or not 1024 < int(port) <= 65535:
        print(json.dumps({"event": "start", "result": "failed", "reason": "LEAD_PORT must be a port above 1024"}), flush=True)
        return 2
    try:
        settings, lead = build(path)
    except (OSError, SettingsError) as error:
        print(json.dumps({"event": "start", "result": "failed", "reason": type(error).__name__}), flush=True)
        return 2
    server = Server((bind, int(port)), lead, settings)
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_args: stop.set())
    threading.Thread(target=lead.work, args=(stop,), name="worker", daemon=True).start()
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    if lead.sessions.enabled:
        threading.Thread(target=lead.sessions.run, args=(stop,), name="sessions", daemon=True).start()
    if lead.wake is not None:
        threading.Thread(target=lead.wake.run, args=(stop,), name="storewake", daemon=True).start()
    if lead.answers.enabled:
        threading.Thread(target=lead.answers.run, args=(stop,), name="answers", daemon=True).start()
        threading.Thread(target=lead.answering.run, args=(stop,), name="answering", daemon=True).start()
        threading.Thread(target=lead.ghost_asks.run, args=(stop,), name="ghostasks", daemon=True).start()
    threading.Thread(target=lead.desk.run, args=(stop,), name="desk", daemon=True).start()
    threading.Thread(target=lead.follow_results, args=(stop,), name="results", daemon=True).start()
    threading.Thread(target=lead.follow_feed, args=(stop,), name="follow", daemon=True).start()
    if lead.mailing.enabled:
        threading.Thread(target=lead.mailing.run, args=(stop,), name="mailing", daemon=True).start()
    threading.Thread(target=lead.triage.run, args=(stop,), name="triage", daemon=True).start()
    threading.Thread(target=lead.sizing.run, args=(stop,), name="sizing", daemon=True).start()
    threading.Thread(target=lead.wording.run, args=(stop,), name="wording", daemon=True).start()
    threading.Thread(target=lead.generalizing.run, args=(stop,), name="generalizing", daemon=True).start()
    threading.Thread(target=lead.facting.run, args=(stop,), name="facting", daemon=True).start()
    threading.Thread(target=lead.splitting.run, args=(stop,), name="splitting", daemon=True).start()
    if lead.purpose.enabled:
        threading.Thread(target=lead.purpose.run, args=(stop,), name="purpose", daemon=True).start()
    if lead.morning_brief.enabled:
        threading.Thread(target=lead.morning_brief.run, args=(stop,), name="morning_brief", daemon=True).start()
    if settings.sessions_url:
        threading.Thread(target=lead.fact_asking.run, args=(stop,), name="factasking", daemon=True).start()
    if lead.steward.enabled:
        threading.Thread(target=lead.steward.run, args=(stop,), name="steward", daemon=True).start()
    if lead.learning.enabled:
        threading.Thread(target=lead.learning.run, args=(stop,), name="learning", daemon=True).start()
    threading.Thread(target=lead.keeping.run, args=(stop,), name="keeping", daemon=True).start()
    threading.Thread(target=lead.orders.run, args=(stop,), name="orders", daemon=True).start()
    threading.Thread(target=lead.asking.run, args=(stop,), name="asking", daemon=True).start()
    threading.Thread(target=lead.unsticking.run, args=(stop,), name="unsticking", daemon=True).start()
    if lead.building.enabled:
        threading.Thread(target=lead.building.run, args=(stop,), name="building", daemon=True).start()
    lead.log.say(event="start", result="listening", port=int(port), business=settings.business, models=[settings.local_model, *settings.frontier_models],
                 sessions=lead.sessions.enabled, answers=lead.answers.enabled)
    stop.wait()
    server.shutdown()
    server.server_close()
    lead.log.say(event="stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
