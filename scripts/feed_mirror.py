#!/usr/bin/env python3
"""The tick's step after "Update the Status issue", when `accounts.source`
is `broker`: leave a copy of the status feed with the account broker in the
lab, so that screens inside the lab (a board, a messenger bridge) can show
it without holding any GitHub credential. docs/status-feed.md, "The mirror
in the lab".

    python3 scripts/feed_mirror.py "$RUNNER_TEMP/feed.json"

What this step does:
  * reads the feed from the file the step before it left
    (`scripts/status.py --update … --feed-out`): the document this tick
    built, in this job. It reads no issue: the Status issue's body can be
    edited by anyone who can edit issues here, and what goes to the lab's
    screens must be what the tick built. It holds no GitHub token at all;
  * asks the broker's /healthz how large a feed it takes (`feed_max_bytes`;
    a broker from before ticket 1243 does not say, and takes 256 KiB) and
    cuts this copy to that, its lists evenly with `omitted` saying so
    (feed.fit_file), as the status step cuts the file to FILE_FEED_BYTES.
    The file itself, which the session step reads, is not changed;
  * asks GitHub for an identity token made out to the broker (its audience
    is the broker's address) and masks it in the log;
  * posts the feed to `<AGENT_BROKER_URL>/v1/feed` with that token. The
    broker reads from the token which repository, workflow file, branch,
    runner and environment the job is, takes a feed only from the tick's
    job, and files it under the business it has configured for this
    repository. Nothing in the request names a business.

The feed is a display, and so is its copy. Whatever goes wrong here is a
warning on the run and never a failed tick: this script always exits 0, and
the next tick tries again. It is tried once: no retries.

It does nothing, quietly, when business.yml says `accounts.source:
github-secrets` (there is no broker) or when AGENT_BROKER_URL is not set.

The identity token is the reason the tick's job has `id-token: write`. It
is good for this one thing: the broker gives the tick's identity no ticket
and no account's token (docs/security.md, "The account broker").

Reads: the file named as its argument, AGENT_BROKER_URL (a repository
variable), and the runner's own ACTIONS_ID_TOKEN_REQUEST_URL and
ACTIONS_ID_TOKEN_REQUEST_TOKEN.

Standard library only.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, feed, prompts, runtime  # noqa: E402

# The most this step sends: what every screen that reads the mirror takes
# (1.5 MiB; agentlib/feed.py says which), not the 4 MiB the broker takes. A
# broker that says less (/healthz `feed_max_bytes`) gets less.
MAX_FEED_BYTES = feed.MIRROR_FEED_BYTES
# What a broker takes that does not say: every broker from the mirror's
# first day to ticket 1243 took 256 KiB, and its /healthz has no
# `feed_max_bytes`. Neither does one that does not answer /healthz.
SILENT_BROKER_FEED_BYTES = 262144
# The broker's /healthz answer is a few fields.
MAX_HEALTH_BYTES = 4096
# The broker in the lab is deployed apart from this repository's workflows
# (the lab pins its image by digest), so for a while it can be older than
# this step. A broker from before the mirror existed has no route for the
# feed and takes no body over 1024 bytes on any route, and it refuses by
# size before it looks at the path: it answers 413 to a feed over 1024
# bytes (every real one) and 404 to a smaller one. This step never sends
# more than the broker says it takes (or, when it says nothing, than
# SILENT_BROKER_FEED_BYTES, which every broker with the route takes), so a
# 413 can only be that.
OLDER_BROKER = (404, 413)


class NotMirrored(Exception):
    """Why the feed was not left with the broker. The message is for the
    run's log; it never holds a token."""


def read_feed(path: str) -> dict:
    """The feed in the file the status step left: one JSON object with the
    schema this script knows."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_FEED_BYTES * 8 + 1)
    except FileNotFoundError:
        raise NotMirrored("this tick left no status feed to mirror (the step that updates the Status issue says why)") from None
    except OSError as error:
        raise NotMirrored(f"the status feed's file could not be read ({type(error).__name__})") from None
    if len(raw) > MAX_FEED_BYTES * 8:
        raise NotMirrored("the status feed's file is far larger than a feed")
    try:
        document = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise NotMirrored("the status feed's file is not JSON") from None
    schema = document.get("schema") if isinstance(document, dict) else None
    if isinstance(schema, bool) or schema != feed.SCHEMA:
        raise NotMirrored(f"the status feed's file holds no feed this script knows (not an object with schema {feed.SCHEMA})")
    return document


def encode(document: dict, limit: int = MAX_FEED_BYTES) -> bytes:
    """The feed as it is sent: compact JSON in ASCII, at most `limit`
    bytes (what the broker takes)."""
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(payload) > limit:
        raise NotMirrored(f"the feed is {len(payload)} bytes, more than the broker takes ({limit})")
    return payload


def broker_takes(broker: str) -> int:
    """How large a feed the broker takes: its /healthz `feed_max_bytes`, at
    most MAX_FEED_BYTES, or SILENT_BROKER_FEED_BYTES when it does not say (a
    broker from before ticket 1243, or no answer). No credential is sent."""
    request = urllib.request.Request(f"{broker}/healthz", method="GET", headers={"Accept": "application/json", "User-Agent": "agent-feed-mirror"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_HEALTH_BYTES)
    except (OSError, http.client.HTTPException):
        return SILENT_BROKER_FEED_BYTES
    said = answer.get("feed_max_bytes") if status == 200 else None
    if isinstance(said, bool) or not isinstance(said, int) or said < 1024:
        return SILENT_BROKER_FEED_BYTES
    return min(said, MAX_FEED_BYTES)


def send(broker: str, identity: str, payload: bytes) -> None:
    """One POST of the feed to the broker, or NotMirrored with the reason.
    No proxy, no redirect, no retry."""
    request = urllib.request.Request(f"{broker}/v1/feed", data=payload, method="POST", headers={
        "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-feed-mirror"})
    try:
        status, _answer = brokerclient.answer(request)
    except OSError as error:
        raise NotMirrored(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status == 200:
        return
    if status in OLDER_BROKER and len(payload) <= MAX_FEED_BYTES:
        raise NotMirrored(f"the account broker in the lab is older than this workflow: it has no route for the status feed yet (it answered {status}). "
                          "Nothing is wrong with the feed or with this job. The lab pins the broker's image by digest; this warning ends when it "
                          "pins one built after the mirror was merged (docs/setup.md)")
    reasons = {
        403: "the account broker refused this job's identity. It takes a feed only from the tick's job: tick.yml on the default branch, started by its "
             "schedule or a dispatch, on the lab lane, in the `agents` environment. The broker's log has the reason",
        400: "the account broker did not take the document as a feed",
        429: "the account broker took another feed for this business a moment ago",
        503: "the account broker cannot verify identity tokens right now (GitHub's signing keys were out of its reach)",
    }
    raise NotMirrored(reasons.get(status, f"the account broker answered {status}"))


def mirror(path: str) -> str:
    """Leave the feed with the broker. Returns one sentence about what was
    done; raises NotMirrored (or anything else) when it was not."""
    cfg = config.load()
    if cfg.accounts_source != "broker":
        return f"accounts.source is `{cfg.accounts_source}`: there is no broker, so the feed has no mirror."
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return "AGENT_BROKER_URL is not set: the feed is not mirrored."
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotMirrored("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    here, expected = runtime.env("GITHUB_REPOSITORY"), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotMirrored(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    if not path:
        raise NotMirrored("no file was named: the workflow passes the file the status step left")
    # First the feed. The identity token is asked for only when there is
    # something to send.
    document = read_feed(path)
    # Cut to what this broker takes, evenly as the status step cuts the file:
    # the lab may run a broker older than this step.
    limit = broker_takes(broker)
    # `proposed_more` is for the session store's cards, which the session step tells from the file: nobody reads it here.
    payload = encode(feed.fit_file({k: v for k, v in document.items() if k != "proposed_more"}, limit), limit)
    try:
        # The audience is the broker's own address, as for a ticket: the
        # broker accepts no other, and nothing else accepts this one.
        identity = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotMirrored(str(error)) from None
    send(broker, identity, payload)
    return f"The status feed of {prompts.one_line(str(document.get('generated_at') or 'this tick'), 40)} was left with the account broker, for screens inside the lab."


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        print(mirror(arguments[0] if len(arguments) == 1 else ""))
    except BaseException as error:  # noqa: BLE001  (a display: nothing here may fail the tick, not even a stray exit)
        if isinstance(error, KeyboardInterrupt):
            raise
        words = str(error) if isinstance(error, NotMirrored) else f"{type(error).__name__}: {error}"
        print(f"::warning::the status feed was not mirrored into the lab: {prompts.one_line(words, 500)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
