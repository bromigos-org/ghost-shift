#!/usr/bin/env python3
"""A model job's token step when `accounts.source` is `broker`: exchange this
job's one-time ticket for its account's Claude token.

The job holds nothing GitHub signed: its job token is empty and it cannot
ask for an identity token. What it has is a ticket that a trusted job of the
same run got for it (scripts/account_ticket.py). The broker in the lab gives
the account's token for that ticket once and forgets the ticket.

What this step does with what it is given:
  * the ticket comes in the ticket job's sealed file (agentlib/sealed.py),
    which the step before fetched by id into $RUNNER_TEMP/sealed-ticket/:
    never through this step's `env:`, which GitHub prints in the log before
    the step starts, so no mask could come in time (a tenant's run,
    2026-12-09). The file must have the hash the ticket job
    announced (ACCOUNT_TICKET_SHA256); the slot it is read from is
    ACCOUNT_TICKET_SLOT (`ticket`, or a trial's second, `ticket_local`);
  * the ticket is masked in the log (`::add-mask::`) before anything else;
  * it is sent to the broker, which answers with the account's token;
  * that token is masked before anything else happens to it, and goes to
    the step output `token` and nowhere else; the workflow passes that
    output to the one step that runs the model;
  * any failure ends the step: there is no fallback and no other source.

By the time the model starts, the ticket is spent: it opens nothing more.

A scheduled job on the lab's own models (`model: local`, docs/schedules.md)
asks for a ticket of purpose `schedule-local`; the broker answers with the
business's model-gateway key (`gateway_key`) and no Claude token. It is
handled the same way and goes to the step output `gateway_key` instead.

When the run's purpose has media (docs/media.md), the broker's answer also
carries this run's media grant: it is masked, written to
$RUNNER_TEMP/agent-media/grant.json (mode 600) for the media kit, and goes
nowhere else; the job removes it at its end.

Likewise, when the run has a session grant (docs/media.md, "The session
grant"), it is masked and written to $RUNNER_TEMP/agent-session/grant.json
(mode 600), where work.py finds it and gives the model the `ghosts` tool.

And when the run has an egress grant (docs/security.md, "The egress grant"),
it is masked and written to $RUNNER_TEMP/agent-egress/grant.json (mode 600),
where the model's step finds it and names it in its proxy URL, so that the
lane's egress proxy knows the connection is this run's.

On the lab's own forge (AGENT_RUN_PLACE is `forge`; docs/security.md, "A
model's run on the forge") there is no ticket. The run's first job registered
it, and this step, the first of the model's job, claims it, once: with the
pod's own token, and with the one the forge gives each job, which says which
job of which run this is. The rest is the same. By the time the model
starts, this pod's one claim is spent.

Reads: AGENT_BROKER_URL (a repository variable: the broker's in-cluster
address), the sealed file $RUNNER_TEMP/sealed-ticket/sealed.json, and its
hash and slot (ACCOUNT_TICKET_SHA256, ACCOUNT_TICKET_SLOT).

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, forgework, runtime, sealed  # noqa: E402
from agentlib.brokerclient import NoToken  # noqa: E402


MEDIA_GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
# Where this run's media grant is left for the media kit (docs/media.md):
# under the runner's temporary directory, which the job removes at its end.
# A scheduled job's feed credentials (the business's Reddit app), for its
# feed reader only: a file the run step reads and removes before any model
# starts (docs/schedules.md, "Feeds").
FEED_CREDENTIALS_DIR = "feed-credentials"
FEED_CREDENTIALS_FILE = "reddit.json"
_FEED_VALUE = re.compile(r"^[A-Za-z0-9_-]{8,200}$")
MEDIA_GRANT_DIR = "agent-media"
MEDIA_GRANT_FILE = "grant.json"
# And this run's session grant, for the `ghosts` tool (scripts/ghosts_mcp.py).
SESSION_GRANT_DIR = "agent-session"
SESSION_GRANT_FILE = "grant.json"
# VECTOR's desk: the business's model-gateway key beside its Claude token,
# for its pass over the call's words on the lab's own model (docs/desk.md,
# "Heard in the call").
GATEWAY_KEY_DIR = "agent-gateway"
# A ghost's Claude run: the scout key (lab models only), for the brief before its writer starts.
SCOUT_KEY_DIR = "agent-scout"
GATEWAY_KEY_FILE = "key"
# And this run's egress grant, for the model's proxy URL (agentlib/egress.py).
EGRESS_GRANT_DIR = "agent-egress"
EGRESS_GRANT_FILE = "grant.json"
# The answer fields the broker may hold back for the proxy (broker/egress.py HELD_FIELDS).
HELD_FIELDS = ("token", "gateway_key", "scout_key")
EGRESS_PROXY_RE = re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{1,5}")
# The broker's /healthz `started_at` (broker.py STARTED_AT).
STARTED_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


class Refused(NoToken):
    """The broker answered and refused the ticket (403)."""


def broker_started_at(broker: str) -> str:
    """When the account broker last started, from its /healthz (no
    credential), or 'unknown'."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{broker}/healthz", timeout=5) as response:
            started = json.loads(response.read(4096)).get("started_at")
    except urllib.error.HTTPError as error:
        error.close()
        return "unknown"
    except (OSError, ValueError, AttributeError):
        return "unknown"
    return started if isinstance(started, str) and STARTED_RE.fullmatch(started) else "unknown"


def redeem_line(outcome: str, waits: list, started: str) -> str:
    """The run's own line about a redeem that was tried again or did not
    succeed, one per job: `redeem outcome=<ok|refused|unreachable|failed>
    retries=<n> broker_started_at=<when or unknown>`. A refusal with the
    broker started after this run's ticket job ended is a start a restart
    voided; the finish job's refund line (`restart=`) is its count."""
    return f"redeem outcome={outcome} retries={len(waits)} broker_started_at={started}"


def redeem(broker: str, ticket: str, sleep=time.sleep) -> str:
    """The account's token for this ticket, or NoToken with the reason."""
    return exchange(broker, ticket, sleep)[0]


def claim_of() -> dict:
    """The run on the forge this pod claims (brokerclient.on_forge)."""
    run, attempt, purpose = (os.environ.get(name, "").strip() for name in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "TICKET_PURPOSE"))
    if not run.isdigit() or not attempt.isdigit() or not PURPOSE_RE.fullmatch(purpose):
        raise NoToken("GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT or TICKET_PURPOSE is missing: a run on the forge is claimed by them.")
    job = os.environ.get("ACTIONS_RUNTIME_TOKEN", "").strip()
    if not brokerclient.JWT_RE.fullmatch(job):
        raise NoToken("ACTIONS_RUNTIME_TOKEN is not the token the forge gives each job: this run cannot be claimed without it.")
    brokerclient.mask(job)
    return {"run_id": run, "run_attempt": attempt, "purpose": purpose, "job_token": job}


def exchange(broker: str, ticket: str, sleep=time.sleep, claim: dict | None = None) -> tuple[str, dict]:
    """(the account's token, the broker's whole answer), or NoToken. With
    `claim`, a run on the forge: the pod's own token is the proof, read again
    for each try (the broker's 503 spends nothing of it)."""
    status, data = brokerclient.post(broker, "/v1/redeem", ticket if claim is None else brokerclient.pod_token, claim, sleep=sleep,
                                     wait_for=brokerclient.patience())
    if status == 409 and data.get("error") == "not_registered":
        raise NoToken("the account broker has no such run waiting: the run's first job did not register it for this job, or this is a later attempt. A run on the "
                      "forge is started anew, never again.")
    if status == 403 and claim is not None:
        raise Refused("the account broker refused this pod's claim: the run or the pod has claimed before, this job is not that run's, or it is not one of "
                      "the company's model pods. The engine starts a new run; this one stays closed. The broker's log has the reason.")
    if status == 403:
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
        rerun = (f' This is attempt {attempt} of the run: "Re-run failed jobs" runs this job again but not its ticket job, '
                 "so this job was handed the first attempt's ticket, which is spent.") if attempt.isdigit() and int(attempt) > 1 else ""
        raise Refused("the account broker refused this job's ticket: it was already used, it has expired (a ticket is good for a few "
                      f"hours), or the broker restarted after it was made and kept no state file.{rerun} To run this again, re-run ALL jobs (or let the "
                      "planner restart the work); a ticket is single-use. The broker's log has the reason.")
    if status == 409 and data.get("error") == "account_held":
        raise NoToken(brokerclient.held_words(data))
    if status == 404 and data.get("error") == "no_review_key":
        raise NoToken("the account broker has no review key for this business: its accounts entry has no `review_key` (the review's model-gateway "
                      "key, which the lab's litellm-keys play writes; docs/security.md, \"The gate's key\").")
    if status == 404 and data.get("error") == "no_scout_key":
        raise NoToken("the account broker has no lab-only key for this business: its accounts entry has no `scout_key` (the key to the lab's "
                      "own models, which the lab's litellm-keys play writes; docs/bench.md).")
    if status == 404:
        raise NoToken("the account broker no longer has a token for this account: it was removed after the ticket was made (docs/accounts.md).")
    # A local job's ticket (purpose `schedule-local`) redeems to the
    # business's model-gateway key instead, under its own name.
    value = data.get("token", data.get("gateway_key"))
    # One printable word, or it is not printed at all: a value with a line
    # break in it could not be masked whole.
    if status != 200 or not isinstance(value, str) or not brokerclient.TOKEN_RE.fullmatch(value):
        raise NoToken(f"the account broker answered {status} without a usable token.")
    # Before anything else happens to it.
    brokerclient.mask(value)
    # This run's media grant, if there is one, as early (docs/media.md).
    media = data.get("media")
    if isinstance(media, dict) and isinstance(media.get("grant"), str) and MEDIA_GRANT_RE.fullmatch(media["grant"]):
        brokerclient.mask(media["grant"])
    session = data.get("session")
    if isinstance(session, dict) and isinstance(session.get("grant"), str) and MEDIA_GRANT_RE.fullmatch(session["grant"]):
        brokerclient.mask(session["grant"])
    egress = data.get("egress")
    if isinstance(egress, dict) and isinstance(egress.get("grant"), str) and MEDIA_GRANT_RE.fullmatch(egress["grant"]):
        brokerclient.mask(egress["grant"])
    return value, data


def keep_feed_credentials(feeds, temp_dir: str) -> str:
    """The business's Reddit app, when the broker gave it with a schedule's
    ticket: both values masked, written to <temp>/feed-credentials/reddit.json
    (mode 600) and nowhere else. '' when there is none or it is unusable."""
    reddit = (feeds or {}).get("reddit") if isinstance(feeds, dict) else None
    if not isinstance(reddit, dict) or not temp_dir:
        return ""
    values = [reddit.get("client_id"), reddit.get("client_secret")]
    if not all(isinstance(v, str) and _FEED_VALUE.fullmatch(v) for v in values):
        print("::warning::the account broker's Reddit app credentials were not usable; the feeds use Reddit's public listings.")
        return ""
    for value in values:
        brokerclient.mask(value)
    directory = os.path.join(temp_dir, FEED_CREDENTIALS_DIR)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, FEED_CREDENTIALS_FILE)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"client_id": values[0], "client_secret": values[1]}, handle)
    return path


def keep_media_grant(media, temp_dir: str) -> str:
    """This run's media grant, when the broker gave one (docs/media.md): masked
    (by exchange()), then written to <temp>/agent-media/grant.json (mode 600) for the
    media kit, and nowhere else. Returns the file's path, or '' when there
    is no usable grant. A grant is never required: without one the run has
    no voice and no company storage, and everything else is the same."""
    if not isinstance(media, dict) or not temp_dir:
        return ""
    value, url, expires = media.get("grant"), media.get("url"), media.get("expires_at")
    if not isinstance(value, str) or not MEDIA_GRANT_RE.fullmatch(value):
        print("::warning::the account broker's media grant was not usable; this run has no media kit voice or storage.")
        return ""
    if not isinstance(url, str) or not brokerclient.BROKER_URL_RE.fullmatch(url.rstrip("/")) or not isinstance(expires, int) or isinstance(expires, bool):
        print("::warning::the account broker's media grant was not usable; this run has no media kit voice or storage.")
        return ""
    directory = os.path.join(temp_dir, MEDIA_GRANT_DIR)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, MEDIA_GRANT_FILE)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"grant": value, "url": url.rstrip("/"), "expires_at": expires}, handle)
    return path


def keep_session_grant(session, temp_dir: str) -> str:
    """This run's session grant, when the broker gave one (docs/media.md,
    "The session grant"): masked (by exchange()), then written to
    <temp>/agent-session/grant.json (mode 600) for the `ghosts` tool, and
    nowhere else. Returns the file's path, or '' when there is no usable
    grant. Never required: without one the run has no `ghosts` tool."""
    if not isinstance(session, dict) or not temp_dir:
        return ""
    value, url, expires, anchor = session.get("grant"), session.get("url"), session.get("expires_at"), session.get("anchor")
    usable = (isinstance(value, str) and MEDIA_GRANT_RE.fullmatch(value) and isinstance(url, str) and brokerclient.BROKER_URL_RE.fullmatch(url.rstrip("/"))
              and isinstance(expires, int) and not isinstance(expires, bool) and isinstance(anchor, str) and brokerclient.SESSION_ANCHOR_RE.fullmatch(anchor))
    if not usable:
        print("::warning::the account broker's session grant was not usable; this run has no ghosts tool.")
        return ""
    directory = os.path.join(temp_dir, SESSION_GRANT_DIR)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, SESSION_GRANT_FILE)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        # `google`: the grant also opens the business's Google route (docs/google.md).
        json.dump({"grant": value, "url": url.rstrip("/"), "expires_at": expires, "anchor": anchor,
                   **({"google": True} if session.get("google") is True else {}),
                   # `google_accounts`: which of the business's Google accounts it may use (docs/google.md, "Several accounts").
                   **({"google_accounts": session["google_accounts"]} if session.get("google") is True and isinstance(session.get("google_accounts"), list)
                      and 1 <= len(session["google_accounts"]) <= 8 and all(isinstance(a, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", a)
                                                                            for a in session["google_accounts"]) else {}),
                   # `gcp`: the company's cloud identity (docs/gcp.md); scripts/gcloud-wrap then works in the shell.
                   **({"gcp": True} if session.get("gcp") is True else {}),
                   # `consult`: a writer's run may ask another mind one question (broker/consult.py); the ghosts tool then offers it.
                   **({"consult": True} if session.get("consult") is True else {}),
                   # `runs`: it may read the company's Actions runs, jobs and logs (broker/runreads.py); the ghosts tool then offers it.
                   **({"runs": True} if session.get("runs") is True else {}),
                   # `lab`: which questions about the lab this run may ask (docs/lab-reads.md); the ghosts tool then offers `lab_read`.
                   **({"lab": session["lab"]} if isinstance(session.get("lab"), list) and 1 <= len(session["lab"]) <= 20
                      and all(isinstance(op, str) and re.fullmatch(r"[a-z]{1,20}", op) for op in session["lab"]) else {}),
                   # `records`: its issues, pull requests and ledgers (broker/recordreads.py).
                   **({"records": True} if session.get("records") is True else {}),
                   # `index`: false when the company's list of pages isn't read at the start (ghosts_mcp.py `instructions`).
                   **({"index": False} if session.get("index") is False else {}),
                   # `links`: true when its card's edges come as ids alone, so the start may count the Dossiers linked to it.
                   **({"links": True} if session.get("links") is True else {}),
                   # `acts`: how many acts the run's ticket allows (docs/tools.md); the ghosts tool then offers them.
                   **({"acts": session["acts"]} if isinstance(session.get("acts"), int) and not isinstance(session.get("acts"), bool)
                      and 1 <= session["acts"] <= 3 else {})}, handle)
    return path


def keep_desk_gateway_key(answer: dict, temp_dir: str) -> str:
    """The model-gateway key the broker gives VECTOR's desk beside its Claude
    token: masked, then written to <temp>/agent-gateway/key (mode 600) for
    the desk, and nowhere else. A local job's key (no token beside it) is
    its step output instead, as before. Returns the file's path or ''."""
    value = answer.get("gateway_key") if isinstance(answer, dict) and "token" in answer else None
    if not isinstance(value, str) or not brokerclient.TOKEN_RE.fullmatch(value) or not temp_dir:
        return ""
    brokerclient.mask(value)
    directory = os.path.join(temp_dir, GATEWAY_KEY_DIR)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, GATEWAY_KEY_FILE)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(value)
    return path


def keep_scout_key(answer: dict, temp_dir: str) -> str:
    """The scout key the broker gives a ghost's Claude run beside its token
   : a gateway key that reaches only the lab's own models. Masked,
    then written to <temp>/agent-scout/key (mode 600). The run step reads and
    removes it first thing, before any writer process starts (work.py
    `take_scout_key`). Returns the file's path or ''."""
    value = answer.get("scout_key") if isinstance(answer, dict) and "token" in answer else None
    if not isinstance(value, str) or not brokerclient.TOKEN_RE.fullmatch(value) or not temp_dir:
        return ""
    brokerclient.mask(value)
    directory = os.path.join(temp_dir, SCOUT_KEY_DIR)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, GATEWAY_KEY_FILE)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(value)
    return path


def keep_egress_grant(egress, temp_dir: str) -> str:
    """This run's egress grant, when the broker gave one (docs/security.md,
    "The egress grant"): masked (by exchange()), then written to
    <temp>/agent-egress/grant.json (mode 600) for the model's step, and
    nowhere else. Returns the file's path, or '' when there is no usable
    grant. Never required: without one the run's connections are anonymous
    to the lane's egress proxy (its host list, no repository, no token)."""
    if not isinstance(egress, dict) or not temp_dir:
        return ""
    value, proxy, expires = egress.get("grant"), egress.get("proxy"), egress.get("expires_at")
    usable = (isinstance(value, str) and MEDIA_GRANT_RE.fullmatch(value) and isinstance(proxy, str) and EGRESS_PROXY_RE.fullmatch(proxy)
              and isinstance(expires, int) and not isinstance(expires, bool))
    if not usable:
        print("::warning::the account broker's egress grant was not usable; this run's connections are anonymous to the egress proxy.")
        return ""
    directory = os.path.join(temp_dir, EGRESS_GRANT_DIR)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, EGRESS_GRANT_FILE)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    kept = {"grant": value, "proxy": proxy, "expires_at": expires}
    # The fields the broker held back for the proxy to put in, by
    # name only: with `gateway_key` the model's gateway calls go through the
    # proxy's run port (agentlib/egress.py route_gateway).
    held = egress.get("held")
    if isinstance(held, list):
        names = [name for name in HELD_FIELDS if name in held]
        if names:
            kept["held"] = names
    # The lab forge, when the business's ghosts work there (agentlib/forgework.py): where to push, no token.
    forge = forgework.parse(egress.get("forge"))
    if forge is not None:
        kept["forge"] = forge
    if egress.get("web") is True:
        kept["web"] = True          # a scheduled job that reads the web on the forge goes out by this grant alone (schedule.py)
    if egress.get("home") == "forge":
        kept["home"] = "forge"      # the run reads its repository there: its token ends with it (forgework.py `to_end`)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(kept, handle)
    return path


# The ticket job, as this job fetched its sealed file (`$RUNNER_TEMP/sealed-ticket`).
TICKET_PRODUCER = "ticket"
SLOT_RE = re.compile(r"ticket(_local)?")
PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")


def sealed_ticket() -> str:
    """This job's ticket, from the ticket job's sealed file, checked against
    the hash that job announced. Never from the environment: a ticket in a
    step's `env:` is in the log."""
    slot = os.environ.get("ACCOUNT_TICKET_SLOT", "").strip() or "ticket"
    if not SLOT_RE.fullmatch(slot):
        runtime.fail("ACCOUNT_TICKET_SLOT is not one of the ticket job's slots (`ticket`, `ticket_local`).")
    expected = os.environ.get("ACCOUNT_TICKET_SHA256", "").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        runtime.fail("this job was given no ticket (ACCOUNT_TICKET_SHA256): the ticket job of this run did not hand one on. No token, so no model run.")
    try:
        held = sealed.read(TICKET_PRODUCER, expected)
    except sealed.SealError as error:
        runtime.fail(f"this job's ticket: {error}. No token, so no model run.")
    ticket = held.get(slot, "")
    # Read by its last taker, the file goes: nothing of it is left for the
    # model's step (a trial's first exchange leaves it for the second).
    if slot == "ticket_local" or "ticket_local" not in held:
        try:
            os.remove(sealed.path_of(TICKET_PRODUCER))
        except OSError:
            pass
    if not brokerclient.TICKET_RE.fullmatch(ticket):
        runtime.fail("this job was given no ticket: the ticket job of this run did not seal one. No token, so no model run.")
    return ticket


def main() -> int:
    try:
        cfg = config.load()
    except (config.ConfigError, OSError) as error:
        runtime.fail(f"business.yml: {error}")
    if cfg.accounts_source != "broker":
        runtime.fail(f"business.yml says accounts.source is `{cfg.accounts_source}`, but this job asks the broker. "
                     "Run `python3 scripts/account_source.py --write` so that the workflows match business.yml.")
    # The step output is the only place the token goes. Without the runner's
    # output file this is not a workflow step, and nothing is fetched.
    output = os.environ.get("GITHUB_OUTPUT", "")
    if not output:
        runtime.fail("GITHUB_OUTPUT is not set: this step runs only inside a workflow job.")
    claim, ticket = None, ""
    if brokerclient.on_forge():
        try:
            claim = claim_of()
        except NoToken as error:
            runtime.fail(str(error))
    else:
        ticket = sealed_ticket()
        # Before anything else: a mask is per job, so the ticket job's does not
        # reach this one.
        brokerclient.mask(ticket)
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        runtime.fail("repository variable AGENT_BROKER_URL is missing or is not an address like http://host:port "
                     "(docs/setup.md). No token, so no model run.")
    # A redeem tried again (the broker restarting) or refused says so in
    # one line, with when the broker last started (`redeem_line`).
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        time.sleep(seconds)

    try:
        token, answer = exchange(broker, ticket, sleep, claim)
    except NoToken as error:
        outcome = "refused" if isinstance(error, Refused) else "unreachable" if " is not usable: " in str(error) else "failed"
        print(redeem_line(outcome, waits, broker_started_at(broker)), flush=True)
        runtime.fail(str(error))
    if waits:
        print(redeem_line("ok", waits, broker_started_at(broker)), flush=True)
    gateway = "gateway_key" in answer and "token" not in answer
    with open(output, "a", encoding="utf-8") as handle:
        handle.write(f"{'gateway_key' if gateway else 'token'}={token}\n")
    if gateway:
        print("This job runs on the lab's own models: the account broker gave the model gateway's key for this job's ticket. Both are masked "
              "in this log.")
    else:
        print("This account's Claude token came from the account broker, for this job's ticket. Both are masked in this log.")
    if keep_feed_credentials(answer.get("feeds"), os.environ.get("RUNNER_TEMP", "")):
        print("This scheduled job has the business's Reddit app from the account broker, for its feed reader only. Masked too.")
    if keep_media_grant(answer.get("media"), os.environ.get("RUNNER_TEMP", "")):
        print("This run has a media grant from the account broker: the media kit can speak and store drafts (docs/media.md). It is masked too.")
    if keep_session_grant(answer.get("session"), os.environ.get("RUNNER_TEMP", "")):
        print("This run has a session grant from the account broker: the agent can ask a person and report on its own session "
              "(docs/media.md, \"The session grant\"). It is masked too.")
    if keep_desk_gateway_key(answer, os.environ.get("RUNNER_TEMP", "")):
        print("This desk has the business's model-gateway key from the account broker too, for its pass over the call on the lab's own "
              "model. Masked too.")
    if keep_scout_key(answer, os.environ.get("RUNNER_TEMP", "")):
        print("This run has the scout key from the account broker too: it reaches only the lab's own models, for the brief before the "
              "writer starts, and the run step removes it before then. Masked too.")
    if keep_egress_grant(answer.get("egress"), os.environ.get("RUNNER_TEMP", "")):
        print("This run has an egress grant from the account broker: the lane's egress proxy lets it read its own repository, with a "
              "token the proxy adds on the way out (docs/security.md, \"The egress grant\"). It is masked too.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
