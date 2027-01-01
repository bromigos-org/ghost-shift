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

import contextlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["NoToken", "BROKER_URL_RE", "JWT_RE", "TICKET_RE", "TOKEN_RE", "SESSION_ANCHOR_RE", "RETRY_WAITS", "PATIENCE_SECONDS", "SHORT_PATIENCE", "patience", "waits", "answer", "whole", "NotWhole", "held_words", "mask", "identity_token", "post"]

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
# the starts at the businesses that run the engine.
# AGENT_BROKER_PATIENCE (seconds) sets it for a job; SHORT_PATIENCE, the old
# two minutes, is every other caller's (the shift doctor, the heartbeat).
RETRY_WAITS = (5, 10, 20, 30, 60)
LATER_WAIT = 60
PATIENCE_SECONDS = 8 * 60
SHORT_PATIENCE = sum(RETRY_WAITS)
MIN_PATIENCE, MAX_PATIENCE = 60, 60 * 60
PASSING_STATUSES = (502, 503, 504)


class NoToken(Exception):
    """Why this job gets nothing. The message is for the job's log.
    `restarting`: the broker's last word was that it is restarting (a lab
    update), so a caller can say that instead of "no numbers". `reason`: the
    broker's own word for the 503 it wrote, "" when it said none."""

    def __init__(self, message: str = "", restarting: bool = False, reason: str = ""):
        super().__init__(message)
        self.restarting = restarting
        self.reason = reason


def _restarting(status: int, data: dict) -> bool:
    """The broker's own answer while it stops (broker.py REFUSE_SECONDS):
    503 `{"error": "restarting"}`, given before it reads anything else of
    the request, so the same bearer may be sent again."""
    return status == 503 and isinstance(data, dict) and data.get("error") == "restarting"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _open(request: urllib.request.Request, timeout: float = TIMEOUT_SECONDS):
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


class NotWhole(Exception):
    """An answer with 200 that is over the reader's limit or was cut short: a
    list nobody has read, never one with nothing in it."""


def _answered(request: urllib.request.Request, max_bytes: int, timeout: float) -> tuple[int, bytes]:
    left = _left()
    if left <= 0:
        raise TimeoutError("no time left for it")
    try:
        with _open(request, min(timeout, left)) as response:
            return response.status, response.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read(max_bytes + 1)


def whole(request: urllib.request.Request, max_bytes: int, timeout: float = TIMEOUT_SECONDS) -> tuple[int, dict, int]:
    """(status, JSON object or {}, its bytes), as `answer`, for a list whose
    absence is acted on: with 200, one over `max_bytes` or not whole is
    NotWhole, in words for the tick's warning."""
    status, raw = _answered(request, max_bytes, timeout)
    if status == 200 and len(raw) > max_bytes:
        raise NotWhole(f"the answer is over the {max_bytes // 1024} kB this reader takes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        data = None
    if status == 200 and not isinstance(data, dict):
        raise NotWhole(f"the answer was cut short or is not JSON ({len(raw)} bytes came)")
    return status, data if isinstance(data, dict) else {}, len(raw)


def answer(request: urllib.request.Request, max_bytes: int = MAX_ANSWER_BYTES, timeout: float = TIMEOUT_SECONDS) -> tuple[int, dict]:
    """(status, JSON object or {}) of a request. Raises OSError when there
    was no HTTP answer at all. An answer over `max_bytes` counts as {}.
    `timeout` is for each wait on the connection (the Plane routes, where
    the broker asks Plane before it answers, take longer)."""
    status, raw = _answered(request, max_bytes, timeout)
    if len(raw) > max_bytes:
        return status, {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, {}
    return status, data if isinstance(data, dict) else {}


# When the asks of this process must have ended (`within`, time.monotonic); None: whenever their own limits say.
_BY: list = [None]


def _left() -> float:
    return float("inf") if _BY[0] is None else _BY[0] - time.monotonic()


@contextlib.contextmanager
def within(seconds: float):
    """The asks made inside take `seconds` in all, whatever they do: identity tokens, tries and the waits between them.
    (A connection's timeout is for each wait on it: an answer that keeps trickling in can take longer.)"""
    before, _BY[0] = _BY[0], time.monotonic() + seconds
    try:
        yield
    finally:
        _BY[0] = before


def mask(value: str) -> None:
    """Tell the runner to hide this value in every log line from here on."""
    print(f"::add-mask::{value}", flush=True)


def step_grant() -> str:
    """What the second job of a step on the lab's forge proves itself with: the grant it took (broker/runchain.py `take`), from the
    file AGENT_STEP_GRANT_FILE names; "" in every other job. The broker holds it to the routes its workflow file may use."""
    path = os.environ.get("AGENT_STEP_GRANT_FILE", "")
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            found = json.load(handle).get("grant")
    except (OSError, ValueError, AttributeError):
        found = None
    if not isinstance(found, str) or not TICKET_RE.fullmatch(found):
        raise NoToken("this step's grant (AGENT_STEP_GRANT_FILE) could not be read.")
    mask(found)
    return found


# The forge builds the address of its token endpoint from its public one, which
# no job in the lab can reach. Its runners name the way inside the cluster in
# FORGE_INTERNAL_URL (lab-infra docs/forgejo.md, "What jobs reach").
_FORGE_INSIDE_RE = re.compile(r"http://forgejo-http\.forgejo-[a-z0-9][a-z0-9-]{0,40}\.svc\.cluster\.local:3000")
_FORGE_TOKEN_RE = re.compile(r"https://[a-z0-9][a-z0-9.-]{0,200}(?::[0-9]{1,5})?(/api/actions/_apis/pipelines/workflows/[0-9]{1,20}/idtoken\?placeholder=true)")


def _token_address(url: str) -> str:
    """Where this job asks for its identity token: the runner's own address,
    https. On the lab's forge (AGENT_RUN_PLACE) with FORGE_INTERNAL_URL set,
    the same path at the forge's Service in the cluster, and nowhere else."""
    inside = os.environ.get("FORGE_INTERNAL_URL", "").strip()
    if on_forge() and inside:
        path = _FORGE_TOKEN_RE.fullmatch(url)
        if path is None or not _FORGE_INSIDE_RE.fullmatch(inside):
            raise NoToken("ACTIONS_ID_TOKEN_REQUEST_URL is not the forge's token address, or FORGE_INTERNAL_URL is not the forge's Service in the cluster.")
        return inside + path.group(1)
    if not url.startswith("https://"):
        raise NoToken("ACTIONS_ID_TOKEN_REQUEST_URL is not an https address.")
    return url


def may_ask() -> bool:
    """Whether this process could get an identity token at all: a pod with its own, or a job with the right to ask GitHub."""
    return bool(os.environ.get("AGENT_IDENTITY_FILE") or os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"))


PASS_RE = re.compile(r"[A-Za-z0-9_-]{43}")


def run_pass(variable: str = "LEDGER_PASS_FILE") -> str:
    """This run's pass (scripts/ledger_pass.py), from the file this environment variable names; "" when this job has none."""
    try:
        with open(os.environ.get(variable) or os.devnull, encoding="ascii") as handle:
            value = handle.read(200)
    except (OSError, UnicodeDecodeError):
        return ""
    return value if PASS_RE.fullmatch(value) else ""


def identity_token(audience: str) -> str:
    """This job's identity token from GitHub (on the lab's forge, from the
    forge: `_token_address`), made out to `audience`. Masked in the log
    before it is returned.

    In the lab's shift controller (docs/shift-controller.md) there is no
    GitHub job: AGENT_IDENTITY_FILE names the pod's projected ServiceAccount
    token, made out to the broker by Kubernetes, which the broker checks
    with TokenReview. It is read fresh each time (the kubelet renews it)
    and never printed, not even as a mask."""
    lab = os.environ.get("AGENT_IDENTITY_FILE", "")
    if lab:
        try:
            with open(lab, encoding="ascii") as handle:
                value = handle.read(8192).strip()
        except (OSError, UnicodeDecodeError):
            raise NoToken("the pod's projected token (AGENT_IDENTITY_FILE) could not be read.") from None
        if not JWT_RE.fullmatch(value):
            raise NoToken("the pod's projected token (AGENT_IDENTITY_FILE) is not a token.")
        return value
    grant = step_grant()
    if grant:
        return grant
    if asks_a_forge():
        # A forge's token has no number of its own: two asked for in one second are the same bytes, and the broker
        # takes each once. A random word behind the audience makes each its own (broker/forgeid.py `one_of_a_kind`).
        audience = f"{audience}#{secrets.token_hex(16)}"
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not url or not bearer:
        raise NoToken("this job cannot ask GitHub for an identity token: the job needs `permissions: id-token: write` "
                      "(ACTIONS_ID_TOKEN_REQUEST_URL is not set).")
    url = _token_address(url)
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


# Where a run on the lab forge says it is one (docs/security.md, "A model's
# run on the forge"), and where its model pod's own token is mounted.
RUN_PLACE = "AGENT_RUN_PLACE"
POD_TOKEN_FILE = "/var/run/agent-broker/token"


_STEP_GRANT = re.compile(r"[A-Za-z0-9_-]{32,128}")


def bearer(broker: str) -> str:
    """What this job shows the broker for a route a step of a run's chain may use: a home step on the lab's forge the grant it
    took (RUN_CHAIN_FILE; docs/security.md, "A home run's file"), which the broker holds to that step's own ticket; any other job an identity token."""
    path = os.environ.get("RUN_CHAIN_FILE", "")
    if not path:
        return identity_token(broker)
    try:
        with open(path, encoding="utf-8") as handle:
            grant = json.load(handle)["grant"]
    except (OSError, ValueError, KeyError, TypeError):
        grant = None
    if not isinstance(grant, str) or not _STEP_GRANT.fullmatch(grant):
        raise NoToken("RUN_CHAIN_FILE has no grant: the first step of this job takes the chain.")
    mask(grant)
    return grant


def on_forge() -> bool:
    return os.environ.get(RUN_PLACE, "").strip() == "forge"


def asks_a_forge() -> bool:
    """This job's identity comes from the lab's forge, not from GitHub: its runner says so itself."""
    return on_forge() or "true" in (os.environ.get("FORGEJO_ACTIONS", ""), os.environ.get("GITEA_ACTIONS", ""))


def pod_token() -> str:
    """The model pod's own token, made out to the broker by Kubernetes: read
    fresh each time (the kubelet renews it)."""
    try:
        with open(os.environ.get("AGENT_POD_TOKEN_FILE", "").strip() or POD_TOKEN_FILE, encoding="ascii") as handle:
            value = handle.read(8192).strip()
    except (OSError, UnicodeDecodeError):
        raise NoToken("this pod's own token could not be read: the runner mounts it at /var/run/agent-broker (docs/security.md, "
                      "\"A model's run on the forge\").") from None
    if not JWT_RE.fullmatch(value):
        raise NoToken("this pod's own token is not a token.")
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


_REASON_RE = re.compile(r"[a-z0-9_:]{1,60}")


def _reason(data: dict) -> str:
    """The broker's word for a 503 it wrote (`reason`, else `error`), only
    when it is a plain word; never its other text."""
    for key in ("reason", "error"):
        value = data.get(key)
        if isinstance(value, str) and _REASON_RE.fullmatch(value):
            return value
    return "unavailable"


def post(broker: str, path: str, bearer, body: dict | None = None, sleep=time.sleep, timeout: float = TIMEOUT_SECONDS,
         max_bytes: int = MAX_ANSWER_BYTES, wait_for: float | None = None) -> tuple[int, dict]:
    """POST to the broker with a bearer value. (status, JSON object) of its
    answer. A broker that does not answer, or answers that it cannot serve
    right now (503, or the lab's 502 or 504 while no pod is behind it), is
    tried again, waiting `wait_for` seconds in all (SHORT_PATIENCE when None:
    a caller that would rather report, the shift doctor's; a job's ticket
    exchange passes its `patience()`); then
    NoToken. `timeout` is each wait on the connection (longer for an answer
    that waits on purpose); `max_bytes` the largest answer read (larger
    counts as {}).

    `bearer` is the value itself, or a callable that mints one (an identity
    token minted for the broker), called again for each try.
    An identity token or a ticket is good for one ask: a broker that read it
    and answered 503 itself (a JSON answer: a store behind it failed) may
    have taken it already, and the same value sent again is refused as
    `replayed_token`. So a value that cannot be minted again is
    sent again only when the broker never saw it (no answer, or the lab's
    front answering without JSON); the broker's own 503 for it is NoToken at
    once."""
    data = b"" if body is None else json.dumps(body).encode("utf-8")
    mint = bearer if callable(bearer) else None
    left = waits(SHORT_PATIENCE if wait_for is None else wait_for)
    waited = 0.0
    while True:
        headers = {"Authorization": f"Bearer {mint() if mint is not None else bearer}", "Accept": "application/json", "User-Agent": "agent-account"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{broker}{path}", data=data, method="POST", headers=headers)
        try:
            status, answered = (answer(request) if timeout == TIMEOUT_SECONDS and max_bytes == MAX_ANSWER_BYTES
                                else answer(request, max_bytes=max_bytes, timeout=timeout))
            # A 502 or 504 the broker wrote itself (a JSON answer: a service
            # behind it failed) is its answer; the lab's front says it with no JSON.
            problem = ("" if status not in PASSING_STATUSES or (status != 503 and answered) else
                       "it is restarting (it answered 503 restarting: a lab update or a new image)" if _restarting(status, answered) else
                       "it cannot verify identity tokens right now (it answered 503: GitHub's signing keys were out of its reach)" if status == 503 else
                       f"the lab answered {status} for it (no broker behind its address: restarting?)")
        except OSError as error:
            status, answered, problem = 0, {}, f"it did not answer ({type(error).__name__})"
        if not problem:
            if waited:
                print(f"The account broker answered after {int(waited)} s of waiting.", flush=True)
            return status, answered
        if status == 503 and answered and mint is None and not _restarting(status, answered):
            raise NoToken(f"the account broker at {broker} answered 503 ({_reason(answered)}) after reading this job's one-time bearer, "
                          "which it may have taken already: sent again, it would be refused as replayed. Not tried again. "
                          "No token, so no model run.", reason=_reason(answered))
        if not left or left[0] >= _left():
            raise NoToken(f"the account broker at {broker} is not usable: {problem}, still after {int(waited)} s. Is it running, and may this "
                          "lane reach it? No token, so no model run.", restarting=_restarting(status, answered))
        wait = left.pop(0)
        print(f"The account broker is not usable yet: {problem}. Trying again in {int(wait)} s ({int(waited)} s waited so far).", flush=True)
        sleep(wait)
        waited += wait
