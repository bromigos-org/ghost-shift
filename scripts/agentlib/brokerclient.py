"""Talking to the account broker (`accounts.source: broker`).

Two workflow steps use this, in two different jobs:

  scripts/account_ticket.py   a trusted job (no model): shows the broker the
                              identity token GitHub signed for the job and
                              gets a one-time ticket;
  scripts/account_token.py    the model's job: exchanges that ticket for the
                              account's Claude token.

No proxy from the environment and no redirects: a bearer value goes to the
address it was meant for and nowhere else. Every failure is a NoToken with a
message for the job's log; there is no fallback and no other source.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["NoToken", "BROKER_URL_RE", "JWT_RE", "TICKET_RE", "TOKEN_RE", "SESSION_ANCHOR_RE", "RETRY_WAITS", "PATIENCE_SECONDS", "SHORT_PATIENCE", "patience", "waits", "answer", "held_words", "mask", "identity_token", "post"]

BROKER_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
JWT_RE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
# A ticket: 32 random bytes, URL-safe base64 without padding.
TICKET_RE = re.compile(r"[A-Za-z0-9_-]{43}")
TOKEN_RE = re.compile(r"[!-~]{8,4096}")
# A fleet task's session anchor, as the account broker binds a session grant
# to it (docs/media.md, "The session grant"): the lead's request, the Plane
# item, the issue under its repository's number. The shapes of
# agentlib/sessionids.py ANCHOR_RE for those three, written out here so that
# nothing that talks to the broker imports anything of the store.
SESSION_ANCHOR_RE = re.compile(r"lead:[0-9a-f]{32}|plane:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                               r"|github:[1-9][0-9]{0,18}#[1-9][0-9]{0,9}")
MAX_ANSWER_BYTES = 32768
TIMEOUT_SECONDS = 15
# The broker says 503 when it cannot reach GitHub's signing keys, and a pod
# that is restarting refuses connections (or the lab's front answers 502 or
# 504 while it has no pod behind it): all pass. A refusal never does.
# The first waits, then one more every LATER_WAIT seconds for as long as the
# call's patience allows. A job's broker call waits out a restart (a new
# image, a lab update, a crash) for PATIENCE_SECONDS, within the shortest job
# that makes one (the ticket job's 10 minutes): until 2 Dec 2026 it gave up
# after about two minutes, and a restart that took longer voided 13.5% of
# the starts at the businesses that run the engine (the related change).
# AGENT_BROKER_PATIENCE (seconds) sets it for a job; SHORT_PATIENCE, the old
# two minutes, is every other caller's (the shift doctor, the heartbeat).
RETRY_WAITS = (5, 10, 20, 30, 60)
LATER_WAIT = 60
PATIENCE_SECONDS = 8 * 60
SHORT_PATIENCE = sum(RETRY_WAITS)
MIN_PATIENCE, MAX_PATIENCE = 60, 60 * 60
PASSING_STATUSES = (502, 503, 504)


class NoToken(Exception):
    """Why this job gets nothing. The message is for the job's log."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _open(request: urllib.request.Request, timeout: float = TIMEOUT_SECONDS):
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def answer(request: urllib.request.Request, max_bytes: int = MAX_ANSWER_BYTES, timeout: float = TIMEOUT_SECONDS) -> tuple[int, dict]:
    """(status, JSON object or {}) of a request. Raises OSError when there
    was no HTTP answer at all. An answer over `max_bytes` counts as {}.
    `timeout` is for each wait on the connection (the Plane routes, where
    the broker asks Plane before it answers, take longer)."""
    try:
        with _open(request, timeout) as response:
            status, raw = response.status, response.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return status, {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, {}
    return status, data if isinstance(data, dict) else {}


def mask(value: str) -> None:
    """Tell the runner to hide this value in every log line from here on."""
    print(f"::add-mask::{value}", flush=True)


def identity_token(audience: str) -> str:
    """This job's identity token from GitHub, made out to `audience`.
    Masked in the log before it is returned."""
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not url or not bearer:
        raise NoToken("this job cannot ask GitHub for an identity token: the job needs `permissions: id-token: write` "
                      "(ACTIONS_ID_TOKEN_REQUEST_URL is not set).")
    if not url.startswith("https://"):
        raise NoToken("ACTIONS_ID_TOKEN_REQUEST_URL is not an https address.")
    separator = "&" if "?" in url else "?"
    request = urllib.request.Request(
        f"{url}{separator}audience={urllib.parse.quote(audience, safe='')}",
        headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json", "User-Agent": "agent-account"},
    )
    try:
        status, data = answer(request)
    except OSError as error:
        raise NoToken(f"GitHub's identity token endpoint did not answer ({type(error).__name__}).") from None
    value = data.get("value")
    if status != 200 or not isinstance(value, str) or not JWT_RE.fullmatch(value):
        raise NoToken(f"GitHub's identity token endpoint answered {status} without a token.")
    mask(value)
    return value


def patience(environ=None) -> int:
    """How long this job's broker calls wait out a broker that does not
    answer: AGENT_BROKER_PATIENCE (seconds, held to MIN_PATIENCE..MAX_PATIENCE)
    or PATIENCE_SECONDS."""
    raw = str((os.environ if environ is None else environ).get("AGENT_BROKER_PATIENCE", "")).strip()
    if not raw.isdigit() or len(raw) > 6:
        return PATIENCE_SECONDS
    return max(MIN_PATIENCE, min(MAX_PATIENCE, int(raw)))


def waits(seconds: float) -> list:
    """The waits between tries within `seconds` of waiting in all: RETRY_WAITS,
    then LATER_WAIT each, the last cut to what is left."""
    out, left = [], float(seconds)
    for wait in list(RETRY_WAITS) + [LATER_WAIT] * int(MAX_PATIENCE // LATER_WAIT):
        if left <= 0:
            break
        out.append(min(wait, left))
        left -= out[-1]
    return out


_HELD_UNTIL_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T([0-9]{2}:[0-9]{2}):[0-9]{2}Z")


def held_words(data: dict) -> str:
    """What a job says when the broker holds its account at its limit (409
    `account_held`; docs/accounts.md, "When an account hits its limit"),
    built from the answer's account and end time alone, never its text."""
    account, until = data.get("account"), data.get("until")
    match = _HELD_UNTIL_RE.fullmatch(until) if isinstance(until, str) else None
    if isinstance(account, bool) or not isinstance(account, int) or not 1 <= account <= 99 or match is None:
        return "the account broker holds this account at its usage limit (a run of a business that shares it reported the limit); no model run."
    return (f"account {account} is at its limit until {match.group(1)} UTC" + ("" if until[:10] == time.strftime("%Y-%m-%d", time.gmtime()) else f" on {until[:10]}")
            + ": a run of a business that shares it reported the limit, so the account broker hands out no token for it until then "
              "(docs/accounts.md, \"When an account hits its limit\"). No model run.")


def post(broker: str, path: str, bearer: str, body: dict | None = None, sleep=time.sleep, timeout: float = TIMEOUT_SECONDS,
         max_bytes: int = MAX_ANSWER_BYTES, wait_for: float | None = None) -> tuple[int, dict]:
    """POST to the broker with a bearer value. (status, JSON object) of its
    answer. A broker that does not answer, or answers that it cannot serve
    right now (503, or the lab's 502 or 504 while no pod is behind it), is
    tried again, waiting `wait_for` seconds in all (SHORT_PATIENCE when None:
    a caller that would rather report, the shift doctor's; a job's ticket
    exchange passes its `patience()`); then
    NoToken. `timeout` is each wait on the connection (longer for an answer
    that waits on purpose); `max_bytes` the largest answer read (larger
    counts as {})."""
    data = b"" if body is None else json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {bearer}", "Accept": "application/json", "User-Agent": "agent-account"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(f"{broker}{path}", data=data, method="POST", headers=headers)
    left = waits(SHORT_PATIENCE if wait_for is None else wait_for)
    waited = 0.0
    while True:
        try:
            status, data = (answer(request) if timeout == TIMEOUT_SECONDS and max_bytes == MAX_ANSWER_BYTES
                            else answer(request, max_bytes=max_bytes, timeout=timeout))
            # A 502 or 504 the broker wrote itself (a JSON answer: a service
            # behind it failed) is its answer; the lab's front says it with no JSON.
            problem = ("" if status not in PASSING_STATUSES or (status != 503 and data) else
                       "it cannot verify identity tokens right now (it answered 503: GitHub's signing keys were out of its reach)" if status == 503 else
                       f"the lab answered {status} for it (no broker behind its address: restarting?)")
        except OSError as error:
            status, data, problem = 0, {}, f"it did not answer ({type(error).__name__})"
        if not problem:
            if waited:
                print(f"The account broker answered after {int(waited)} s of waiting.", flush=True)
            return status, data
        if not left:
            raise NoToken(f"the account broker at {broker} is not usable: {problem}, still after {int(waited)} s. Is it running, and may this "
                          "lane reach it? No token, so no model run.")
        wait = left.pop(0)
        print(f"The account broker is not usable yet: {problem}. Trying again in {int(wait)} s ({int(waited)} s waited so far).", flush=True)
        sleep(wait)
        waited += wait
