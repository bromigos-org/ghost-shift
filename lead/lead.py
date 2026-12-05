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

# agentlib/responses.py: beside this file in the image, in scripts/ in the
# repository.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _candidate in (_HERE, os.path.join(os.path.dirname(_HERE), "scripts")):
    if os.path.isfile(os.path.join(_candidate, "agentlib", "responses.py")):
        if _candidate not in sys.path:
            sys.path.insert(0, _candidate)
        break
from agentlib import responses  # noqa: E402
from agentlib import decisions  # noqa: E402  (the decision records' routing, the related change: beside responses.py in the image)
from agentlib import pipeline  # noqa: E402  (the pipeline's counts, the brief's own reader: carried in this image)

import resolutions  # noqa: E402  (beside this file, here and in the image)
import storewake  # noqa: E402  (beside this file, here and in the image)
import triaging  # noqa: E402  (beside this file, here and in the image)
import sizing  # noqa: E402  (the size check: beside this file too)
import wording  # noqa: E402  (the missing "Done when" lines: beside this file too)
import splitting  # noqa: E402  (the parts of an item that names several repositories: beside this file too)
import keeping  # noqa: E402  (the card keeper: beside this file too)
import unsticking  # noqa: E402  (the lead's moves on stopped tickets: beside this file too)
import scheduling  # noqa: E402  (jobs through VECTOR, direction, feedback: beside this file too)
import ghostcoord
import goaling  # noqa: E402  (a change to the goals through VECTOR: beside this file too)
import purposing  # noqa: E402  (the purpose lines' words: beside this file too)
import stewarding  # noqa: E402  (the lines of work's steward: beside this file too)
import learner  # noqa: E402  (learning the owner's answers before answering for him: beside this file too)
import answering  # noqa: E402  (a ghost's question, answered from a basis it can name: beside this file too)
import mailing  # noqa: E402  (the mail keeper: beside this file too)

PROMPTS = os.path.join(_HERE, "prompts")

# The request the bridge sends, and what is checked of it.
MAX_INTAKE_BYTES = 32768
MAX_TEXT_CHARS = 8000
MAX_CONNECTIONS = 16
REQUEST_SECONDS = 5.0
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
# a feed of up to 1 MiB (its MAX_FEED_BYTES; 256 KiB until the related change) and
# keeps it with `` ` < > & @ `` written as six-byte escapes (broker.py
# `parse_feed`), in an envelope of about 100 bytes. Six times that is room
# for any feed it takes. Until 3 Dec 2026 this read took the default 1 MiB.
MAX_FEED_ANSWER_BYTES = 6 * 1024 * 1024 + 65536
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
# sanitizer.py, work.py), copied: this image carries nothing else of it.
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
    # The plan-review trial (sizing.py): a second model reads the
    # size check's splits and high-risk tickets' plans until `trial_until`
    # (a date, UTC), and its verdict is kept beside the plan. '' is off.
    trial_model: str = ""
    trial_until: str = ""
    # The mail keeper (mailing.py; docs/mail.md, "The keeper"): off unless the
    # settings turn it on; a dry run until they say otherwise.
    mail_on: bool = False
    mail_dry_run: bool = True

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
             "repeat_window_seconds", "sessions_url", "sessions_token_file", "outbox_path", "resolutions_cursor_path", "purpose_lines",
             "trial_review", "mail"}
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
    if not isinstance(models, list) or not 1 <= len(models) <= 3 or not all(isinstance(m, str) and _MODEL_RE.fullmatch(m) for m in models):
        raise SettingsError("`frontier_models` must name one to three models, the first one first")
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
    trial = data.get("trial_review", {})
    if (not isinstance(trial, dict) or (trial and set(trial) != {"model", "until"})
            or (trial and (not isinstance(trial["model"], str) or not _MODEL_RE.fullmatch(trial["model"])
                           or not isinstance(trial["until"], str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", trial["until"])))):
        raise SettingsError("`trial_review` is {\"model\": a gateway model, \"until\": \"YYYY-MM-DD\"}, or left out")
    mail = data.get("mail", {})
    if not isinstance(mail, dict) or set(mail) - {"on", "dry_run"} or not all(isinstance(v, bool) for v in mail.values()):
        raise SettingsError("`mail` is {\"on\": true|false, \"dry_run\": true|false}, or left out")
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
        purpose_lines=data.get("purpose_lines", True), trial_model=trial.get("model", ""), trial_until=trial.get("until", ""),
        mail_on=mail.get("on", False), mail_dry_run=mail.get("dry_run", True),
    )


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
# "File a ticket for X, assign it to Y" (docs/lead.md, "Tickets"): an item
# in the company's tracker, filed by the tick, never a start.
TICKET_KIND = "ticket"
_ASSIGNEE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
# How alike the two readings' titles of a ticket must be: the share of
# words they have in common (of all the words either has).
TITLE_AGREEMENT = 0.5
INTENTS = ("request", "question", "statement", "idea")
BRIEF_KEYS = {"goal", "done", "known", "read", "verify"}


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
    data = strict_object(answer, READING_KEYS, frozenset({"assignee"}))
    if data is None or data["intent"] not in INTENTS:
        return None
    size = data["size"]
    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_SIZE or not isinstance(data["paths"], list):
        return None
    if data["intent"] != "request":
        return {"intent": data["intent"], "kind": None, "repo": None, "title": None, "paths": [], "size": 0, "quote": None, "done": None, "assignee": None}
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
        if data[key] is not None and not text_ok(data[key], limit, 1):
            return None
    paths = list(dict.fromkeys(p for p in data["paths"] if path_ok(p)))[:MAX_PATHS]
    if kind == TICKET_KIND:
        # A tracker item touches no repository and no path.
        repo, paths, size = None, [], 0
    return {"intent": "request", "kind": kind, "repo": repo, "title": data["title"], "paths": paths, "size": size, "quote": data["quote"],
            "done": data["done"], "assignee": assignee.strip() if kind == TICKET_KIND and assignee else None}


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

    def __init__(self, settings: Settings, opener=_open, clock=time.monotonic, log: Log | None = None):
        self.settings, self.opener, self.clock = settings, opener, clock
        self.log = log

    def _key(self) -> str:
        return read_secret(self.settings.gateway_key_file, re.compile(r"[!-~]{8,4096}"))

    def chat(self, model: str, system: str, user: str, max_tokens: int = 1200) -> str | None:
        key = self._key()
        if not key:
            return None
        body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0,
                "max_tokens": int(max_tokens), "stream": False, "no-log": True}
        request = urllib.request.Request(f"{self.settings.gateway_url}/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with self.opener(request, self.settings.model_seconds) as response:
                if response.status != 200:
                    return None
                raw = response.read(MAX_ANSWER_BYTES + 1)
            if len(raw) > MAX_ANSWER_BYTES:
                return None
            choice = json.loads(raw.decode("utf-8"))["choices"][0]
            text = choice["message"]["content"]
        except urllib.error.HTTPError as error:
            error.close()
            return None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, KeyError, IndexError, TypeError):
            return None
        if not isinstance(text, str) or choice.get("finish_reason") != "stop" or key in text:
            return None
        return text

    def respond(self, instructions: str, user: str, *, intake_id: str = "", purpose: str = "") -> str | None:
        """The frontier model's answer: the first model, and a later one
        only when the gateway says the one before cannot serve (HTTP 429 or
        5xx twice, no connection twice, or a 400/404 that names the model).
        Never after a model answered: a broken answer is the result."""
        key = self._key()
        if not key:
            return None
        give_up = self.clock() + self.settings.model_seconds
        call_id = secrets.token_hex(16)
        for model in self.settings.frontier_models:
            status, text, response_model = self._respond_one(model, instructions, user, key, give_up)
            self._receipt(call_id, intake_id, purpose, model, status, response_model)
            if status != "unavailable":
                return text
        return None

    def respond_with(self, model: str, instructions: str, user: str) -> str | None:
        """One named model's answer by the Responses API, no fallback (a
        trial measures that model and no other). None on any failure."""
        key = self._key()
        if not key:
            return None
        call_id = secrets.token_hex(16)
        status, text, response_model = self._respond_one(model, instructions, user, key, self.clock() + self.settings.model_seconds)
        self._receipt(call_id, "", "trial", model, status, response_model)
        return text if status == "ok" else None

    def _receipt(self, call_id: str, intake_id: str, purpose: str, model: str, status: str, response_model: str) -> None:
        if self.log is not None:
            self.log.append(time=utc(time.time()), event="model_response", call_id=call_id, intake_id=intake_id, purpose=purpose,
                            model=model, status=status, response_model=response_model)

    def _respond_one(self, model: str, instructions: str, user: str, key: str, give_up: float) -> tuple[str, str | None, str]:
        body = {"model": model, "instructions": instructions, "stream": True, "store": False,
                "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": user}]}]}
        request = urllib.request.Request(f"{self.settings.gateway_url}/v1/responses", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        for _attempt in range(2):
            seconds = give_up - self.clock()
            if seconds < 1:
                return "unavailable", None, ""
            try:
                response = self.opener(request, seconds)
            except urllib.error.HTTPError as error:
                cannot_serve = responses.model_unavailable(error)
                error.close()
                if error.code >= 500 or error.code == 429:
                    continue
                return ("unavailable", None, "") if cannot_serve else ("error", None, "")
            except (urllib.error.URLError, http.client.HTTPException, OSError):
                continue
            with response:
                try:
                    if getattr(response, "status", None) != 200:
                        return "error", None, ""
                    events = responses.sse_events(response, self.clock() + seconds, MAX_STREAM_BYTES, self.clock)
                    completed = responses.completed_response(events)
                    text = responses.response_text(completed)
                except (responses.NoAnswer, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    return "error", None, ""
            reported = completed.get("model")
            response_model = reported if (isinstance(reported, str) and _MODEL_RE.fullmatch(reported)
                                          and redact(reported) == reported and key not in reported) else ""
            return ("error", None, response_model) if key in text else ("ok", text, response_model)
        return "unavailable", None, ""


# ---------------------------------------------------------------- broker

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
        return {0: "unreachable", 403: "refused", 400: "not_taken", 413: "too_large", 429: "full"}.get(status, f"answered_{status}")

    def admin_read(self, names, provenance: str, intake_id: str) -> tuple:
        """(status, answer) of the broker's counts read for the lead
        (`/v1/lead/admin/read`): the reads the lab marks `lead: true`, for
        a founder's own chat only. A slow admin system takes its time."""
        body = {"schema": 1, "queries": list(names), "asked": {"provenance": provenance, "intake_id": intake_id}}
        return self._call("POST", "/v1/lead/admin/read", json.dumps(body, separators=(",", ":")).encode("ascii"), 256 * 1024, 170)

    def feed(self) -> dict | None:
        """This business's status feed, from the broker's mirror, or None."""
        status, data = self._call("GET", "/v1/lead/feed", max_bytes=MAX_FEED_ANSWER_BYTES, seconds=15)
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
        status, data = self._call("GET", f"/v1/lead/results?since={int(since)}", seconds=1.5)
        if status != 200 or not isinstance((data or {}).get("results"), list) or not isinstance(data.get("next"), int):
            return [], since
        return [r for r in data["results"] if isinstance(r, dict)], data["next"]


# ------------------------------------------------------------------ log

class Log:
    """An append-only file of JSON lines: every intake (its text, redacted)
    and every outcome. Until the notebook exists (in the lab, a database
    and object storage) it is all the lead keeps. Past `max_bytes` it takes
    no more and says so in the process log."""

    def __init__(self, path: str, max_bytes: int, out=None):
        self.path, self.max_bytes = path, max_bytes
        self.out = out or (lambda line: (sys.stdout.write(line + "\n"), sys.stdout.flush()))
        self._lock = threading.Lock()

    def append(self, **entry) -> bool:
        line = json.dumps(entry, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        with self._lock:
            try:
                size = os.path.getsize(self.path) if os.path.exists(self.path) else 0
                if size + len(line) + 1 > self.max_bytes:
                    self.say(event="log", result="full", path=self.path)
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
            return "sent"
        if status in (400, 413):
            self._drop(len(lines))
            self.say(event="sessions", result="dropped", status=status, events=len(good))
            return "dropped"
        self.say(event="sessions", result="kept", status=status, events=len(good))
        return "kept"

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
        intake = {"type": "intake.received", "session": session, "occurred_at": received, "actor": {"kind": "person", "id": who},
                  "source": {"adapter": "lead", "key": f"intake/{job.ref}"}, "class": "sensitive",
                  "payload": {"intake_id": job.intake_id, "ref": job.ref, "channel": job.channel, "provenance": job.provenance,
                              "received_at": job.received_at or None, "quote": job.text[:MAX_QUOTE]}}
        result = {"type": "intake.outcome", "session": session, "occurred_at": now, "actor": {"kind": "lead", "id": f"lead-{business}"},
                  "source": {"adapter": "lead", "key": f"outcome/{job.intake_id}"}, "class": "work",
                  "payload": {"intake_id": job.intake_id, "outcome": outcome, "request_id": request_id or None, "line": line,
                              "repo": more.get("repo"), "kind": more.get("kind"), "agreement": more.get("agreement")}}
        return [intake, result]


# ------------------------------------------------------------------ lead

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


class Lead:
    def __init__(self, settings: Settings, gateway: Gateway, broker: Broker, log: Log, clock=time.time, new_id=lambda: secrets.token_hex(16),
                 sessions: Sessions | None = None):
        self.settings, self.gateway, self.broker, self.log, self.clock, self.new_id = settings, gateway, broker, log, clock, new_id
        self.gateway.log = log
        self.sessions = sessions or Sessions(settings, log.say)
        # The answers to requests in the session store (resolutions.py).
        self.answers = resolutions.Answers(settings, log, broker.leave, lambda: read_secret(settings.sessions_token_file), redact, _open, clock)
        # Woken by the store's changes instead of each thread's clock (storewake.py).
        self.wake = storewake.StoreWake(settings.sessions_url, lambda: read_secret(settings.sessions_token_file),
                                        log=lambda **fields: log.say(**fields)) if settings.sessions_url else None
        self.answers.wake = self.wake
        self._refs_lock = threading.Lock()
        self._refs: dict = {}
        self._remember_from_log()
        self.reading_prompt = _load_prompt("reading.md")
        self.brief_prompt = _load_prompt("brief.md")
        self.jobs: queue.Queue = queue.Queue(maxsize=settings.queue_size)
        self._results_lock = threading.Lock()
        self._cursor = 0
        self._titles: dict = {}
        # Whose each ticket the lead asked for is, as the owner said it (for "Filed ACME-12 for ...").
        self._assignees: dict = {}
        self._repos: tuple | None = None
        self._repos_at = -1e18
        # Jobs, direction and feedback (scheduling.py): the job details'
        # prompt, what the tick said that the owner has not heard yet, and
        # the drafts waiting for their pull request.
        self.schedule_prompt = _load_prompt("schedule.md")
        self.goals_prompt = _load_prompt("goals.md")
        self._pending: list = []
        self._drafts: dict = {}
        self._carded: set = set()
        self.desk = scheduling.Desk(self, _open, lambda: read_secret(settings.sessions_token_file), clock)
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
        # The mail keeper (mailing.py): the lab's model sorts each new mail; code decides what each sort does.
        self.mail_prompt = _load_prompt("mail.md")
        self.mailing = mailing.Mailing(self, {"block": _block, "strict_object": strict_object, "redact": redact,
                                             "new_tag": lambda: secrets.token_hex(8)}, clock)
        # The tickets the tick holds for the size check (sizing.py).
        self.size_prompt = _load_prompt("size.md")
        self.size_review_prompt = _load_prompt("size-review.md")
        self.sizing = sizing.Sizing(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                           "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The tracker items whose "Done when" line the lead writes (wording.py).
        self.words_prompt = _load_prompt("words.md")
        self.wording = wording.Wording(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                              "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The tracker items that name several repositories, which the lead splits into parts (splitting.py).
        self.parts_prompt = _load_prompt("parts.md")
        self.splitting = splitting.Splitting(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                                    "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The stopped tickets the lead moves on (unsticking.py; docs/lead.md, "Moving stopped work on").
        self.unstick_prompt = _load_prompt("unstick.md")
        self.unsticking = unsticking.Unsticking(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                                       "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)
        # The purpose lines' words (purposing.py).
        self.purpose = purposing.Purpose(self, {"block": _block, "strict_object": strict_object, "redact": redact, "load_prompt": _load_prompt},
                                         _open, lambda: read_secret(settings.sessions_token_file), clock)
        # Each line of work's people, kept current by rule (stewarding.py).
        self.steward = stewarding.Stewarding(self, {"block": _block, "strict_object": strict_object, "redact": redact, "load_prompt": _load_prompt},
                                             _open, lambda: read_secret(settings.sessions_token_file), clock)
        # Learning the owner's answers (learner.py): on only while the feed's `learning` says so.
        self.learning = learner.Learning(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "redact": redact,
                                                "load_prompt": _load_prompt}, _open, lambda: read_secret(settings.sessions_token_file), clock)
        # The owner's cards the lead reads again (keeping.py).
        self.keep_prompt = _load_prompt("keep.md")
        self.keeping = keeping.Keeping(self, {"block": _block, "strict_object": strict_object, "text_ok": text_ok, "one_line": one_line,
                                              "redact": redact, "utc": utc, "max_title": MAX_TITLE}, clock)

    redact = staticmethod(redact)

    def job_for(self, ref: str):
        with self._refs_lock:
            held = self._refs.get(ref)
        return held[0] if held else None

    # -- a message delivered twice ------------------------------------------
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
            if not isinstance(entry, dict) or now - at > self.settings.repeat_window_seconds:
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
            return None, job

    # -- the HTTP side ------------------------------------------------------
    def intake(self, data: dict) -> dict:
        """One message of the owner's (already checked for its shape). The
        answer comes within `answer_seconds`; a pass that takes longer goes
        on, and what came of it is said the next time (`earlier`). The same
        message again (its `ref`) within the window gets the first one's
        answer, and nothing new is read, filed or logged."""
        text = redact(data["text"])
        earlier_job, job = self._repeat_or_new(data["ref"], lambda: Job(self.new_id(), text, data["provenance"], data["channel"], data["ref"],
                                                                         data["received_at"]))
        if earlier_job is not None:
            self.log.say(event="intake", result="repeat", intake_id=earlier_job.intake_id)
            if earlier_job.done.wait(self.settings.answer_seconds) and earlier_job.answer is not None:
                return dict(earlier_job.answer, earlier=[])
            return {"outcome": "working", "line": "Got it; I'm still reading that one, and I'll say what came of it next time.",
                    "intake_id": earlier_job.intake_id, "earlier": []}
        intake_id = job.intake_id
        self.log.append(event="intake", time=utc(self.clock()), intake_id=intake_id, channel=data["channel"], ref=data["ref"],
                        provenance=data["provenance"], received_at=data["received_at"], text=text)
        coordinated = ghostcoord.intake(self, job)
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
            try:
                job = self.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.process(job)
            except Exception as error:  # noqa: BLE001  (one bad pass must not stop the worker)
                self.log.say(event="pass", result="error", reason=type(error).__name__)
                self._finish(job, "kept", "I kept that, but something went wrong on my side and nothing was filed.")

    def _finish(self, job: Job, outcome: str, line: str, request_id: str = "", kept: str = "", **more) -> dict:
        line = one_line(line, 600)
        # `kept`: what the log and the store keep instead of the line said (a
        # pipeline answer's numbers are the founder's alone).
        kept = one_line(kept, 600) if kept else line
        now = utc(self.clock())
        # The title and size are kept with the outcome: a later answer to a
        # request in this request's session reuses them (resolutions.py).
        self.log.append(event="outcome", time=now, intake_id=job.intake_id, outcome=outcome, line=kept, request_id=request_id or None,
                        **{k: v for k, v in more.items() if k not in ("earlier", "quote")})
        self.log.say(event="pass", outcome=outcome, intake_id=job.intake_id)
        if self.sessions.enabled:
            self.sessions.record(self.sessions.intake_events(job, self.settings.business, outcome, kept, request_id, now, more))
        job.answer = {"outcome": outcome, "line": line, "intake_id": job.intake_id}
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

    def poll_results(self) -> None:
        """The broker's results since the last read: kept as sentences for
        the owner's next message, and a job's draft gets its card."""
        with self._results_lock:
            results, last = self.broker.results(self._cursor)
            if last < self._cursor:
                # The broker restarted: its numbers began again.
                results, last = self.broker.results(0)
            self._cursor = last
            out = self._pending
            for result in results:
                if result.get("outcome") == "propose" and result.get("rule") in ("schedule.draft", "goals.draft"):
                    self.open_card(result)
                if str(result.get("rule") or "").startswith(("triage.", "size.", "size-", "words.", "parts.", "keep.")):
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

    def repos(self) -> tuple | None:
        if self.clock() - self._repos_at > 60 or self._repos is None:
            found = self.broker.repos()
            if found is not None:
                self._repos, self._repos_at = found, self.clock()
        return self._repos

    # -- one pass -----------------------------------------------------------
    def read(self, text: str, repos: tuple | None, intake_id: str = "") -> tuple:
        """The two readings, side by side; each None if it could not be had."""
        tag = secrets.token_hex(8)
        names = ", ".join(repos) if repos else "(the list is not available right now: give the name the message uses, or null)"
        instructions = self.reading_prompt.replace("@KINDS@", ", ".join(self.settings.kinds)).replace("@REPOS@", names)
        user = _block("OWNER MESSAGE", text, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.settings.local_model, instructions, user)
            found["local"] = parse_reading(answer, self.settings.kinds, repos or ()) if answer is not None else None

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.gateway.respond(instructions, user, intake_id=intake_id, purpose="reading")
        frontier = parse_reading(answer, self.settings.kinds, repos or ()) if answer is not None else None
        thread.join(self.settings.model_seconds + 5)
        return found.get("local"), frontier, answer is not None

    def process(self, job: Job) -> dict:
        settings, text = self.settings, job.text
        repos = self.repos()
        local, frontier, frontier_answered = self.read(text, repos, job.intake_id)
        if not frontier_answered:
            return self._finish(job, "kept", "I kept that, but nothing starts: the model that checks requests is not reachable right now.")
        if frontier is None:
            return self._finish(job, "kept", "I kept that, but nothing starts: I could not read it clearly enough to act on.")
        asks = [reading for reading in (frontier, local) if reading and reading["intent"] == "request"]
        if not asks and frontier["intent"] == "question" and (local is None or local["intent"] == "question") and _PIPELINE_RE.search(text):
            return self.pipeline_pass(job)
        if not asks:
            return self._finish(job, "noted", "Noted, nothing to start.", intent=frontier["intent"])
        chosen = asks[0]
        if any(reading["kind"] == TICKET_KIND for reading in asks):
            return self.ticket(job, local, frontier)
        agreed = (local is not None and local["intent"] == frontier["intent"] == "request" and local["kind"] == frontier["kind"]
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
        repo = chosen["repo"]
        if repo is None or (repos is not None and repo not in repos):
            return self._finish(job, "noted", f"Noted, but I could not tell which repository that is for, so nothing was filed: {title}.")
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
        brief = self.write_brief(text, chosen, title, repo, paths, size, job.intake_id)
        if brief is None:
            return self._finish(job, "kept", f"I kept that, but nothing starts: the model that writes the brief did not answer clearly: {title}.")
        request = {
            "request_id": self.new_id(), "business": settings.business, "kind": chosen["kind"], "repo": repo, "title": title,
            "body": self.render(brief, paths, size), "paths": paths, "size": min(size, MAX_SIZE),
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote[:MAX_QUOTE]},
            "agreement": "agreed" if agreed else "split", "decided_at": utc(self.clock()),
        }
        taken = self.broker.leave(request)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so nothing was filed: {title}.",
                                request_id=request["request_id"], title=title, quote=request["source"]["quote"])
        self._titles[request["request_id"]] = title
        alone = (agreed and job.provenance == "owner_verified" and chosen["kind"] in settings.start_kinds and paths and all(concrete(p) for p in paths)
                 and size <= settings.max_changed_lines)
        if alone:
            done = one_line(redact(brief["done"]), 200).rstrip(".")
            return self._finish(job, "starting", f"Starting: {title} (an agent picks it up within a tick unless policy asks you first). Done means: {done}.",
                                request_id=request["request_id"], repo=repo, kind=chosen["kind"], agreement=request["agreement"], paths=paths, title=title,
                                quote=request["source"]["quote"], size=request["size"])
        return self._finish(job, "proposing", f"I'm filing it as a proposal: {title}; it waits for your agent-ready label.", request_id=request["request_id"],
                            repo=repo, kind=chosen["kind"], agreement=request["agreement"], paths=paths, title=title, quote=request["source"]["quote"],
                            size=request["size"])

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
        """The two readings of a job's details; each None if not had."""
        tag = secrets.token_hex(8)
        listed = "\n".join(f"- {job}: {info['name']} ({info['when']})" for job, info in sorted(jobs.items())) or "(none yet)"
        instructions = self.schedule_prompt.replace("@JOBS@", listed).replace("@TOOLS@", ", ".join(scheduling.TOOLS))
        user = _block("OWNER MESSAGE", text, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.settings.local_model, instructions, user)
            found["local"] = scheduling.parse_schedule_reading(strict_object(answer, scheduling.SCHEDULE_KEYS)) if answer is not None else None

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.gateway.respond(instructions, user, intake_id=intake_id, purpose="schedule")
        frontier = scheduling.parse_schedule_reading(strict_object(answer, scheduling.SCHEDULE_KEYS)) if answer is not None else None
        thread.join(self.settings.model_seconds + 5)
        return found.get("local"), frontier

    def schedule_pass(self, job: Job, text: str, title: str) -> dict:
        feed = self.broker.feed()
        if feed is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot see the list of jobs right now.")
        jobs = scheduling.jobs_of(feed)
        local, frontier = self.read_schedule(text, jobs, job.intake_id)
        if frontier is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I could not read the job clearly enough.")
        if not scheduling.agree(local, frontier):
            return self._finish(job, "kept", "I kept that, but nothing was drafted: my two readings of the job disagree on what it does, when it runs, "
                                             "what it reads or what it may file. Say it once more, plainly.")
        why = scheduling.refusal(frontier, jobs)
        if why:
            return self._finish(job, "noted", f"Noted, but nothing was drafted: {why}.")
        quote = text.strip()[:MAX_QUOTE]
        return self.draft(job, scheduling.edit_of(frontier), jobs, feed, quote, "asked")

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
            "request_id": self.new_id(), "business": self.settings.business, "kind": scheduling.SCHEDULE_KIND, "repo": repo, "title": title,
            "body": json.dumps(edit, ensure_ascii=True, separators=(",", ":"), sort_keys=True), "paths": [f"schedules/{edit['id']}.md"], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote or title},
            "agreement": "agreed", "decided_at": utc(self.clock()),
        }
        taken = self.broker.leave(request)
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
        """The two readings of a change to the goals; each None if not had."""
        tag = secrets.token_hex(8)
        instructions = (self.goals_prompt.replace("@GOALS@", goaling.listing(goals)).replace("@STATUS@", goals["status"] or "unknown")
                        .replace("@QUARTER@", goals["quarter"] or "unknown"))
        user = _block("OWNER MESSAGE", text, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.settings.local_model, instructions, user)
            found["local"] = goaling.parse_goal_reading(strict_object(answer, goaling.GOAL_KEYS), goals) if answer is not None else None

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.gateway.respond(instructions, user, intake_id=intake_id, purpose="goals")
        frontier = goaling.parse_goal_reading(strict_object(answer, goaling.GOAL_KEYS), goals) if answer is not None else None
        thread.join(self.settings.model_seconds + 5)
        return found.get("local"), frontier

    def goals_pass(self, job: Job, text: str) -> dict:
        """A change to the goals (docs/goals.md): both readings must agree on
        the change, then it is drafted for the owner's yes. Only his own
        words draft it (the tick refuses any other provenance)."""
        feed = self.broker.feed()
        goals = goaling.goals_of(feed)
        if feed is None or goals is None:
            return self._finish(job, "kept", "I kept that, but nothing was drafted: I cannot see the goals right now.")
        local, frontier = self.read_goals(text, goals, job.intake_id)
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
            "request_id": self.new_id(), "business": self.settings.business, "kind": goaling.GOALS_KIND, "repo": repo,
            "title": title if len(title) >= MIN_TITLE else "Goals: a change",
            "body": json.dumps(edit, ensure_ascii=True, separators=(",", ":"), sort_keys=True), "paths": [goaling.GOALS_PATH], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": text.strip()[:MAX_QUOTE] or title},
            "agreement": "agreed", "decided_at": utc(self.clock()),
        }
        taken = self.broker.leave(request)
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
            return self._finish(job, "kept", f"I kept that, but I could not tell for sure that you want a ticket, so nothing was filed: {title}.",
                                kind=TICKET_KIND)
        if not titles_agree(local["title"], frontier["title"]) or (local["assignee"] or "").casefold() != (frontier["assignee"] or "").casefold():
            return self._finish(job, "kept", f"I kept that, but I read the ticket two ways (its title or whose it is), so nothing was filed: {title}. "
                                "Say it again with the title and the owner.", kind=TICKET_KIND)
        quote = next((reading["quote"] for reading in (frontier, local) if reading["quote"] and reading["quote"] in text), None)
        if quote is None:
            return self._finish(job, "dropped", f"I kept that, but I could not tie it to your exact words, so nothing was filed: {title}.")
        assignee = frontier["assignee"] or ""
        done = one_line(redact(frontier["done"] or ""), 300)
        request = {
            "request_id": self.new_id(), "business": self.settings.business, "kind": TICKET_KIND, "repo": "", "title": title,
            "body": f"Done when: {done}" if done else title, "paths": [], "size": 1,
            "source": {"intake_id": job.intake_id, "provenance": job.provenance, "quote": quote[:MAX_QUOTE]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "tracker", "assignee": assignee,
        }
        taken = self.broker.leave(request)
        if taken not in ("queued", "known"):
            return self._finish(job, "kept", f"I kept that, but the fleet did not take it ({taken.replace('_', ' ')}), so nothing was filed: {title}.",
                                request_id=request["request_id"], title=title, kind=TICKET_KIND)
        self._titles[request["request_id"]] = title
        self._assignees[request["request_id"]] = assignee
        whose = f" for {assignee}" if assignee else ""
        return self._finish(job, "starting", f"Filing a ticket{whose} in the tracker within a tick: {title}.", request_id=request["request_id"],
                            kind=TICKET_KIND, title=title, assignee=assignee or None, quote=request["source"]["quote"])

    def write_brief(self, text: str, reading: dict, title: str, repo: str, paths: list, size: int, intake_id: str = "") -> dict | None:
        tag = secrets.token_hex(8)
        read = json.dumps({"kind": reading["kind"], "repo": repo, "title": title, "paths": paths, "size": size}, ensure_ascii=True)
        user = _block("OWNER MESSAGE", text, tag) + _block("WHAT WAS READ FROM IT", read, tag) + "\nNow answer with the one JSON object.\n"
        answer = self.gateway.respond(self.brief_prompt, user, intake_id=intake_id, purpose="brief")
        return parse_brief(answer) if answer is not None else None

    @staticmethod
    def render(brief: dict, paths: list, size: int) -> str:
        """The issue's brief, in six fixed parts. The boundaries and the
        size are this code's, from the readings; the rest is the model's,
        redacted. (The tick neutralises it again and adds the footer.)"""
        def clean(value: str) -> str:
            return redact(value).strip()

        parts = [
            "## Goal", clean(brief["goal"]), "", f"Done when: {one_line(clean(brief['done']), 300)}", "",
            "## What is known", clean(brief["known"]) or "Nothing beyond the goal.", "",
            "## Read first", "\n".join(f"- `{path}`" for path in brief["read"]) or "- (nothing named)", "",
            "## Boundaries", "This change may touch only: " + (", ".join(f"`{path}`" for path in paths) or "(nothing declared: a person decides)") + ".", "",
            "## Verify", "\n".join(f"Verify: {one_line(clean(line), 300)}" for line in brief["verify"]), "",
            "## Size", f"About {size} changed lines.",
        ]
        return "\n".join(parts)[:MAX_BODY]


# ------------------------------------------------------------------ HTTP

def parse_intake(body: bytes) -> dict | None:
    """What the bridge sends, strictly, or None."""
    if len(body) > MAX_INTAKE_BYTES:
        return None
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"text", "provenance", "channel", "ref", "received_at"}:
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
        return self._send(404 if self.path != "/v1/intake" else 405, {"error": "not found" if self.path != "/v1/intake" else "method not allowed"})

    def do_POST(self):
        lead: Lead = self.server.lead
        if self.path != "/v1/intake":
            return self._send(404 if self.path != "/healthz" else 405, {"error": "not found" if self.path != "/healthz" else "method not allowed"})
        expected = read_secret(self.server.settings.intake_token_file)
        match = _BEARER_RE.fullmatch(self.headers.get("Authorization") or "")
        if not expected or match is None or not hmac.compare_digest(match.group(1).encode(), expected.encode()):
            lead.log.say(event="intake", result="refused", reason="token", remote=self.client_address[0])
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
            lead.log.say(event="intake", result="refused", reason="shape", remote=self.client_address[0])
            return self._send(400, {"error": "bad request"})
        return self._send(200, lead.intake(data))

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
        print(json.dumps({"event": "start", "result": "failed", "reason": str(error)[:300]}), flush=True)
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
    threading.Thread(target=lead.desk.run, args=(stop,), name="desk", daemon=True).start()
    if lead.mailing.enabled:
        threading.Thread(target=lead.mailing.run, args=(stop,), name="mailing", daemon=True).start()
    threading.Thread(target=lead.triage.run, args=(stop,), name="triage", daemon=True).start()
    threading.Thread(target=lead.sizing.run, args=(stop,), name="sizing", daemon=True).start()
    threading.Thread(target=lead.wording.run, args=(stop,), name="wording", daemon=True).start()
    threading.Thread(target=lead.splitting.run, args=(stop,), name="splitting", daemon=True).start()
    if lead.purpose.enabled:
        threading.Thread(target=lead.purpose.run, args=(stop,), name="purpose", daemon=True).start()
    if lead.steward.enabled:
        threading.Thread(target=lead.steward.run, args=(stop,), name="steward", daemon=True).start()
    if lead.learning.enabled:
        threading.Thread(target=lead.learning.run, args=(stop,), name="learning", daemon=True).start()
    threading.Thread(target=lead.keeping.run, args=(stop,), name="keeping", daemon=True).start()
    threading.Thread(target=lead.unsticking.run, args=(stop,), name="unsticking", daemon=True).start()
    lead.log.say(event="start", result="listening", port=int(port), business=settings.business, models=[settings.local_model, *settings.frontier_models],
                 sessions=lead.sessions.enabled, answers=lead.answers.enabled)
    stop.wait()
    server.shutdown()
    server.server_close()
    lead.log.say(event="stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
