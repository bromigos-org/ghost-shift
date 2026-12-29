#!/usr/bin/env python3
"""Keeps the workflow files in the form `accounts.source` in business.yml asks
for.

A job that runs a model gets its Claude token in one of two ways, and a
workflow file has to be written for one of them: which jobs exist, what each
may do with its job token and which secrets it names cannot be decided while
a run is under way.

  broker          In front of every model job there is a small trusted
                  `ticket` job: no model, nothing of a target repository,
                  only this repository's scripts. It alone may ask GitHub
                  for an identity token (`id-token: write`), in the
                  account's environment, and gets a one-time ticket from
                  the account broker in the lab (scripts/account_ticket.py).
                  The model job has an empty job token, names no
                  environment and no secret, and exchanges the ticket for
                  its account's token (scripts/account_token.py).
  github-secrets  No ticket jobs and no identity tokens anywhere. The model
                  job has an empty job token and is in the account's
                  `agent-account-<n>` environment, whose one secret,
                  CLAUDE_CODE_OAUTH_TOKEN, is the token.

The tick differs too, in one job. With the broker, its job leaves a copy of
the status feed there for screens inside the lab (scripts/feed_mirror.py,
which posts the file the status step left), fetches the lead's pending
start requests from it before the plan and reports what became of them
after (scripts/lead_tick.py, docs/lead.md), and does the same for the
ready items of the business's trackers, Plane and Linear
(scripts/tickets_tick.py, docs/tickets.md), and sends the items for the
tracker after Act: six more steps, and `id-token: write` for the identity
token those steps show the broker. That
job runs no model and has nothing of a target repository on its machine,
and the broker gives its identity no ticket. Its last three steps keep what
the session store needs of the tick and start sessions-tick.yml, the session
store's run, whose one job has `id-token: write` with the broker too (for
the session step's routes only) and lacks it with github-secrets. With github-secrets there is
no broker: the steps and the permission are absent, no workflow asks for an
identity token at all, no request of the lead ever reaches the tick, and
policy.yml is read by nothing.

Everything else is the same in both. What differs is defined here, piece by
piece, so the change is mechanical and goes both ways without loss:

    python3 scripts/account_source.py            # check: do the workflows match business.yml?
    python3 scripts/account_source.py --write    # rewrite them so they do

tests/test_workflows.py checks the files against business.yml, and checks
both forms against the rules for a model's job and for a ticket job.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config  # noqa: E402

__all__ = ["SPECS", "ASKED", "MIRROR", "WAKE", "WAKE_PERMISSION", "PLANNER_WATCH", "PLANNER_WATCH_PERMISSION", "ONE_GRANT", "SESSIONS", "SESSIONS_PERMISSION", "OBSERVE", "OBSERVE_PERMISSION", "KEEP", "KEEP_PERMISSION", "READERS", "LATE_READERS", "READER_PERMISSION", "CACHE_LOOKUPS", "CACHE_LOOKUP_PERMISSION", "LEAD_WRITE_PERMISSION", "SESSIONS_STEP", "HOMES_STEP", "TURN_STEP", "LEAD_FETCH_STEP", "LEAD_REPORT_STEP", "PLANE_FETCH_STEP", "PLANE_REPORT_STEP", "TICKETS_FETCH_STEP", "TICKETS_REPORT_STEP", "LEDGERS_FETCH_STEP", "TRACKER_CREATE_STEP", "form", "to_broker", "to_github_secrets", "convert", "FormError"]

# Per workflow file: (the job that runs a model, the ticket job in front of
# it, the purpose the ticket is asked for). The broker's configuration lists
# the same purposes per workflow file.
SPECS = {
    "work.yml": (("agent", "ticket", "author"), ("claude", "ticketreview", "second-review")),
    "review.yml": (("claude", "ticket", "review"),),
    "schedule.yml": (("model", "ticket", "schedule"),),
    # VECTOR's desk (docs/desk.md): its machine runs the brain for a call.
    "desk.yml": (("desk", "ticket", "desk"),),
    # The loop guard's bench (docs/bench.md): its ticket redeems to the
    # business's lab-only key, never a Claude token.
    "bench.yml": (("bench", "ticket", "bench"),),
}
# The purpose a ticket job sends, where it is not the fixed word above: a
# scheduled job's model job is Claude (`schedule`) or the lab's own models
# (`schedule-local`, docs/schedules.md "Which model"), as its prepare job
# decided. One word from that trusted job; the broker accepts only the
# purposes its configuration lists for the workflow file.
ASKED = {"schedule": "${{ needs.prepare.outputs.purpose }}",
         # A ghost's coding run on GPT (docs/how-it-works.md, "Which model
         # writes"): the gateway's key, purpose `author-gpt`; else Claude's.
         # The lab's own model (the `lab` family): `author-local`, the same key.
         "author": "${{ inputs.family == 'gpt' && 'author-gpt' || inputs.family == 'lab' && 'author-local' || 'author' }}"}

# Per workflow file: (the job whose step asks the lab's gate model, the
# ticket job in front of it). With the broker, that step exchanges a ticket of
# purpose `review-gate` for the business's model-gateway key, so no model key
# is kept in GitHub (docs/security.md, "The gate's key"); with github-secrets
# it reads the secret REVIEW_GATEWAY_KEY, as the broker form does while its
# ticket did not come (a broker that does not list the purpose yet). The
# ticket job waits for what the gate's job waits for, so the start check
# (the `prepare` job) has passed before any ticket is asked for.
GATE = {"work.yml": ("gate", "gateticket"), "review.yml": ("gate", "gateticket")}
GATE_PURPOSE = "review-gate"
GATE_JOB = """\
  # accounts.source: broker. The gate's one-time ticket (purpose
  # `review-gate`), which the `@MODEL@` job exchanges at the account broker
  # for the business's model-gateway key: no model key is kept in GitHub
  # (docs/security.md, "The gate's key"). No model runs here. It runs under
  # the run's account environment only so the broker can check its identity
  # (account 0 means no Claude reviewer; account 1 supplies identity only).
  @TICKET@:
    name: Ticket (review-gate)
    needs: @NEEDS@
    if: @CONDITION@
    runs-on: @RUNNER@
    environment: agent-account-${{ inputs.account == '0' && '1' || inputs.account }}
    timeout-minutes: 10
    permissions:
      # Checking out this repository's scripts.
      contents: read
      # Asking GitHub for the identity token the broker checks.
      id-token: write
    # The sealed file's id and hash: never the ticket itself.
    outputs:
      ticket: ${{ steps.upload_sealed.outputs.artifact-id }}
      ticket_sha256: ${{ steps.ticket.outputs.ticket_sha256 }}
    defaults:
      run:
        shell: bash
    steps:
      - name: Check out this repository
@CHECKOUT@
        with:
          persist-credentials: false

      # Looks only, as in every ticket job.
      - name: Check the runner
        run: bash scripts/ensure-runner.sh --check-only

      - name: Get a one-time ticket from the account broker
        id: ticket
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          TICKET_PURPOSE: review-gate
        run: python3 scripts/account_ticket.py

@SEAL@"""
_GATE_KEY = "          REVIEW_GATEWAY_KEY: ${{ secrets.REVIEW_GATEWAY_KEY }}\n"
# With github-secrets the gate job reads REVIEW_GATEWAY_KEY from the `agents`
# environment; with the broker it is a model job like any other (no
# environment, the key from its own ticket), and nothing of it is a secret.
_GATE_ENVIRONMENT = "    environment: agents\n"
GATE_STEP_ENV = """\
          # accounts.source: broker. The gateway key, from the account broker
          # for this run's `review-gate` ticket; no model key is kept in GitHub.
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          # The sealed file's hash (the step before fetched it): never the ticket.
          GATE_TICKET_SHA256: ${{ needs.@TICKET@.outputs.ticket_sha256 }}
"""


def _gate_to_broker(text: str, name: str) -> str:
    if name not in GATE:
        return text
    model, ticket = GATE[name]
    span = _span(text, model)
    if span is None or _span(text, ticket) is not None:
        raise FormError(f"job `{model}` is missing, or `{ticket}` is already there")
    block = text[span[0]:span[1]]
    if block.count(_GATE_KEY) != 1 or block.count(_GATE_ENVIRONMENT) != 1 or "GATE_TICKET" in block or "sealed-ticket" in block:
        raise FormError(f"job `{model}` is not in the github-secrets form for the gate")
    checkout = _CHECKOUT_RE.search(text)
    if checkout is None:
        raise FormError("no pinned actions/checkout to copy for the gate's ticket job")
    needs, condition, runner = _one(_NEEDS_RE, block, "needs"), _one(_IF_RE, block, "if"), _one(_RUNNER_RE, block, "runs-on")
    names = _names(needs.group(1))
    job = (GATE_JOB.replace("@SEAL@", SEAL_STEP).replace("@TICKET@", ticket).replace("@MODEL@", model).replace("@CHECKOUT@", checkout.group(0))
           .replace("@NEEDS@", _needs_line(names)[len("    needs: "):-1]).replace("@CONDITION@", condition.group(1)).replace("@RUNNER@", runner.group(1)))
    block = block.replace(needs.group(0), _needs_line(names + [ticket]), 1)
    block = block.replace(condition.group(0), f"    if: {condition.group(1)}{_suffix(ticket)}\n", 1)
    block = block.replace(_GATE_ENVIRONMENT, "", 1).replace(_GATE_KEY, GATE_STEP_ENV.replace("@TICKET@", ticket), 1)
    # The fetch of the gate's ticket, right before the step that asks the gate.
    lines = block.splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if line.startswith("          GATE_TICKET_SHA256: "))
    start = at
    while start >= 0 and not lines[start].startswith("      - "):
        start -= 1
    while start > 0 and lines[start - 1].startswith("      #"):
        start -= 1
    lines[start:start] = [FETCH_STEP.replace("@TICKET@", ticket)]
    return text[:span[0]] + job + "".join(lines) + text[span[1]:]


def _gate_to_secrets(text: str, name: str) -> str:
    if name not in GATE:
        return text
    model, ticket = GATE[name]
    span = _span(text, ticket)
    if span is None:
        raise FormError(f"job `{ticket}` is missing")
    text = text[:span[0]] + text[span[1]:]
    span = _span(text, model)
    if span is None:
        raise FormError(f"job `{model}` is missing")
    block = text[span[0]:span[1]]
    needs, condition, runner = _one(_NEEDS_RE, block, "needs"), _one(_IF_RE, block, "if"), _one(_RUNNER_RE, block, "runs-on")
    names, env, fetch = _names(needs.group(1)), GATE_STEP_ENV.replace("@TICKET@", ticket), FETCH_STEP.replace("@TICKET@", ticket)
    if (not names or names[-1] != ticket or not condition.group(1).endswith(_suffix(ticket)) or block.count(env) != 1 or _GATE_ENVIRONMENT in block
            or block.count(fetch) != 1):
        raise FormError(f"job `{model}` is not in the broker form for the gate")
    block = block.replace(fetch, "", 1)
    block = block.replace(needs.group(0), _needs_line(names[:-1]), 1)
    block = block.replace(condition.group(0), f"    if: {condition.group(1)[:-len(_suffix(ticket))]}\n", 1)
    block = block.replace(runner.group(0), runner.group(0) + _GATE_ENVIRONMENT, 1).replace(env, _GATE_KEY, 1)
    return text[:span[0]] + block + text[span[1]:]


# Per workflow file: the job that, with the broker, leaves the status feed
# there. The broker takes a feed from this workflow file's job and no other.
MIRROR = {"tick.yml": "tick"}

# Per workflow file: the job that, with the broker, asks it for the lab's
# numbers (POST /v1/observe; docs/shift-doctor.md). In both forms the job is
# there and runs the same step; with github-secrets it lacks the one
# permission, so it cannot ask and hands nothing on.
OBSERVE = {"schedule.yml": "observe", "desk.yml": "records", "cache.yml": "publish"}
OBSERVE_PERMISSION = """\
      # accounts.source: broker. For one step, "Get the lab's numbers": it
      # asks GitHub for an identity token (OIDC) made out to the account
      # broker, which checks that it is this job's (schedule.yml, the
      # environment `agents`) and answers with the numbers of the queries
      # the lab configured. Nothing else comes of it: the broker gives this
      # job's identity no ticket, no feed and no account's token. This job
      # may have the permission because it runs no model, holds no GitHub
      # token and has nothing of a target repository on its machine.
      id-token: write
"""
# The desk's records job (docs/desk.md): the call records through the
# broker's `meeting` route, the same read a meeting job's observe job makes.
DESK_READ_PERMISSION = """\
      # accounts.source: broker. For one step, "Read the call records": it
      # asks GitHub for identity tokens (OIDC) made out to the
      # account broker, which checks that each is this job's (desk.yml, the
      # environment `agents`) and answers with one call's record from the
      # business's tracker, read only. Nothing else comes of it: the broker
      # gives this job's identity no ticket, no feed and no account's token.
      # This job may have the permission because it runs no model and has
      # nothing of a target repository on its machine.
      id-token: write
"""
# The sandbox caches' publish job (docs/caches.md): a signed upload of one
# checked archive and its manifest, through the broker's cache routes.
CACHE_PERMISSION = """\
      # accounts.source: broker. For one step, "Upload it and commit its
      # manifest": it asks GitHub for identity tokens (OIDC) made out to the
      # account broker, which checks that each is this job's (cache.yml, the
      # environment `agents`) and answers with a signed upload of one object
      # of the business's caches, and keeps its manifest. Nothing else comes
      # of it: no ticket, no feed and no account's token. This job may have
      # the permission because it runs nothing of a repository, holds no
      # GitHub token and never opens the archive it sends.
      id-token: write
"""
# The always-on desk's two workflows (docs/desk-always-on.md; the broker's
# deskcalls.py): the call's page, memory and records handed to the broker
# before the call, and the call's outputs fetched from it after. With
# github-secrets there is no broker, so no always-on desk and nobody starts them.
DESK_PREPARE_PERMISSION = """\
      # accounts.source: broker. For one step, "Read the records and offer
      # the call": it asks GitHub for identity tokens (OIDC) made out to the
      # account broker, which checks that each is this job's (desk-prepare.yml,
      # the environment `agents`), answers the call records read only and takes
      # the call's page for the offer this run was started for. Nothing else
      # comes of it: no ticket, no feed and no account's token. This job may
      # have the permission because it runs no model and has nothing of a
      # target repository on its machine.
      id-token: write
"""
DESK_FINISH_PERMISSION = """\
      # accounts.source: broker. For one step, "Fetch the desk's result": it
      # asks GitHub for an identity token (OIDC) made out to the account
      # broker, which checks that it is this job's (desk-finish.yml, the
      # environment `agents`) and hands the call's outputs once. Nothing else
      # comes of it: no ticket, no feed and no account's token. This job may
      # have the permission because it runs no model and has nothing of a
      # target repository on its machine.
      id-token: write
"""
OBSERVE["desk-prepare.yml"] = "offer"
OBSERVE["desk-finish.yml"] = "fetch"
OBSERVE_PERMISSIONS = {"schedule.yml": OBSERVE_PERMISSION, "desk.yml": DESK_READ_PERMISSION, "cache.yml": CACHE_PERMISSION,
                       "desk-prepare.yml": DESK_PREPARE_PERMISSION, "desk-finish.yml": DESK_FINISH_PERMISSION}
_OBSERVE_AFTER = "      contents: read\n"

# Per workflow file: the job that, with the broker, keeps an owners-only
# job's digest in the session store (POST /v1/schedule/digest; docs/
# schedules.md, "Owners only"). With github-secrets there is no broker and
# the job lacks the one permission.
KEEP = {"schedule.yml": "keep"}
KEEP_PERMISSION = """\
      # accounts.source: broker. For one step, "Keep the digest in the
      # session store": it asks GitHub for an identity token (OIDC) made out
      # to the account broker, which checks that it is this workflow's job
      # in the environment `agents` and relays an owners-only job's digest
      # to the session store, which refuses it for any other job. Nothing
      # else comes of it: no ticket, no feed, no account's token, no number.
      # This job may have the permission because it runs no model, holds no
      # GitHub token and has nothing of a target repository on its machine.
      id-token: write
"""

# Per workflow file: the job that, with the broker, fetches the ledgers this
# run's first job reads from the session store (docs/sessions.md, "The ledgers
# in the store") and hands that job one file of this run.
# In both forms the job is there; with github-secrets it lacks the one
# permission, and its steps, which ask for a broker, do nothing.
READERS = {"work.yml": "ledgers", "review.yml": "ledgers", "schedule.yml": "ledgers"}
# A second such job, later in the run, for a later job that reads the ledgers
# (work.yml's `ledgers_publish`, beside the review, for publish and record):
# the same permission, in both forms the same as the first.
LATE_READERS = {"work.yml": "ledgers_publish"}


def _readers(name: str) -> list:
    return [READERS[name]] + ([LATE_READERS[name]] if name in LATE_READERS else []) if name in READERS else []
READER_PERMISSION = """\
      # accounts.source: broker. For the steps that reach the broker, "Fetch
      # the ledgers" (and in work.yml's first such job "Look up the MCP
      # kit"): they ask GitHub for identity tokens (OIDC) made out to the
      # account broker, which checks that each is this job's (this workflow,
      # the environment `agents`) and answers with the ledgers' lines the
      # session store holds, or the hashes of the MCP kit's archives in the
      # sandbox cache, read only. "Ask for this run's pass" gets the one thing
      # that writes: a pass good for this run's own ledger lines, sealed for
      # the job that writes them (docs/security.md, "A run's pass"). Nothing
      # else comes of it: no ticket, no feed. This job may have the permission
      # because it runs no model, holds no GitHub token and has nothing of a
      # target repository on its machine; the jobs it hands its files to hold
      # the GitHub token and never an identity token.
      id-token: write
"""


def _reader_to_broker(text: str, name: str) -> str:
    for job in _readers(name):
        span = _span(text, job)
        if span is None:
            raise FormError(f"job `{job}` is missing")
        block = text[span[0]:span[1]]
        if READER_PERMISSION in block or block.count(_OBSERVE_AFTER) != 1:
            raise FormError(f"job `{job}` has the broker's permission already, or no place for it")
        text = text[:span[0]] + block.replace(_OBSERVE_AFTER, _OBSERVE_AFTER + READER_PERMISSION, 1) + text[span[1]:]
    return text


def _reader_to_secrets(text: str, name: str) -> str:
    for job in _readers(name):
        span = _span(text, job)
        if span is None:
            raise FormError(f"job `{job}` is missing")
        block = text[span[0]:span[1]]
        if block.count(_OBSERVE_AFTER + READER_PERMISSION) != 1:
            raise FormError(f"the broker's permission of job `{job}` is not where scripts/account_source.py writes it")
        text = text[:span[0]] + block.replace(_OBSERVE_AFTER + READER_PERMISSION, _OBSERVE_AFTER, 1) + text[span[1]:]
    return text


# Per workflow file: the job that, with the broker, asks it which of the
# repository's dependency caches are kept (POST /v1/cache/lookup; docs/
# caches.md, "A repository's caches in a run"). In both forms the
# job is there; with github-secrets it lacks the one permission, and its steps
# ask for a broker, so they do not run. With the broker the job runs only with
# something to ask (CACHE_LOOKUP_ASKED): the model's job starts behind a
# skipped one there (REVIEW_ONLY_PREFIX), which it does not in the other form.
CACHE_LOOKUPS = {"work.yml": "cachelookup"}
CACHE_LOOKUP_ASKED = " && needs.prepare.outputs.repo_cache_ask != '' && needs.prepare.outputs.review_only != 'true'"
CACHE_LOOKUP_PERMISSION = """\
      # accounts.source: broker. For one step, "Look up the repository's
      # caches": it asks GitHub for identity tokens (OIDC) made out to the
      # account broker, which checks that each is this job's (work.yml, the
      # environment `agents`) and answers with the hashes of the
      # repository's archives in the sandbox cache, read only. Nothing else
      # comes of it: no ticket, no feed, no write. This job may have the
      # permission because it runs no model, holds no GitHub token and has
      # nothing of the repository on its machine but the names and hashes
      # the prepare job handed on.
      id-token: write
"""


# The job that waits for the lab forge's checks on the commits before their
# review (POST /v1/forge/checks; docs/how-it-works.md, "The full suite before
# review"; control#2863): the same, in both forms.
LAB_WAITS = {"work.yml": "labcheck"}
LAB_WAIT_PERMISSION = """\
      # accounts.source: broker. For the step that waits for the lab's checks:
      # it asks GitHub for identity tokens (OIDC) made out to the account
      # broker, one an ask, which checks that each is this job's (work.yml,
      # the environment `agents`), has the lab forge start its checks on the
      # commit the verify job passed, and answers with their names and words.
      # Nothing else comes of it: no ticket, no feed, no token of the forge.
      # This job may have the permission because it runs no model, holds no
      # GitHub token and has nothing of the repository on its machine but the
      # commit's number.
      id-token: write
"""

# The job that hands an approved change to the broker, which opens its lab pull
# request (POST /v1/forge/pull; docs/merge-queue.md, "The lab forge's lane";
# control#2863): the same, in both forms.
LAB_PULLS = {"work.yml": "labpr"}
LAB_PULL_PERMISSION = """\
      # accounts.source: broker. For the step that opens the lab pull request:
      # it asks GitHub for identity tokens (OIDC) made out to the account
      # broker, one an ask, which checks that each is this job's (work.yml,
      # the environment `agents`), then opens the approved change's pull
      # request on the lab forge and approves it at that commit, as the two
      # ghosts. Nothing else comes of it: no ticket, no feed, no token of the
      # forge. This job may have the permission because it runs no model,
      # holds no GitHub token and has nothing of the repository on its machine
      # but the finish job's one file, read only with the hash it announced.
      id-token: write
"""


def _lookups(name: str) -> list:
    return [(jobs[name], permission) for jobs, permission in ((CACHE_LOOKUPS, CACHE_LOOKUP_PERMISSION), (LAB_WAITS, LAB_WAIT_PERMISSION),
                                                              (LAB_PULLS, LAB_PULL_PERMISSION)) if name in jobs]


def _lookup_to_broker(text: str, name: str) -> str:
    for job, permission in _lookups(name):
        span = _span(text, job)
        if span is None:
            raise FormError(f"job `{job}` is missing")
        block = text[span[0]:span[1]]
        if permission in block or block.count(_OBSERVE_AFTER) != 1:
            raise FormError(f"job `{job}` has the broker's permission already, or no place for it")
        block = block.replace(_OBSERVE_AFTER, _OBSERVE_AFTER + permission, 1)
        if job == CACHE_LOOKUPS.get(name):
            line = _one(_IF_RE, block, "if").group(0)
            block = block.replace(line, line.rstrip("\n") + CACHE_LOOKUP_ASKED + "\n", 1)
        text = text[:span[0]] + block + text[span[1]:]
    return text


def _lookup_to_secrets(text: str, name: str) -> str:
    for job, permission in _lookups(name):
        span = _span(text, job)
        if span is None:
            raise FormError(f"job `{job}` is missing")
        block = text[span[0]:span[1]]
        if block.count(_OBSERVE_AFTER + permission) != 1:
            raise FormError(f"the broker's permission of job `{job}` is not where scripts/account_source.py writes it")
        block = block.replace(_OBSERVE_AFTER + permission, _OBSERVE_AFTER, 1)
        if job == CACHE_LOOKUPS.get(name):
            condition = _one(_IF_RE, block, "if").group(1)
            if not condition.endswith(CACHE_LOOKUP_ASKED):
                raise FormError(f"job `{job}` does not say that it runs only with something to ask")
            block = block.replace(condition, condition[:-len(CACHE_LOOKUP_ASKED)], 1)
        text = text[:span[0]] + block + text[span[1]:]
    return text


# Per workflow file: the job that, with the broker, asks it whether Plane
# rang the bell (POST /v1/wake; the early tick, docs/plane.md). With
# github-secrets there is no broker and the job lacks the one permission.
WAKE = {"heartbeat.yml": "beat"}
WAKE_PERMISSION = """\
      # accounts.source: broker. Asking the account broker whether Plane
      # rang the bell (the early tick, docs/plane.md): one identity token
      # (OIDC) made out to the broker, which checks that it is this job's
      # (heartbeat.yml, the default branch) and answers one bit. Nothing
      # else comes of it: no ticket, no feed, no account's token, no item.
      id-token: write
"""
_WAKE_AFTER = "      actions: write\n"
# The planner watch (docs/shift-doctor.md, "When the planner stops"): with the
# broker it reads the control repository's kept runs from the session store,
# so its half-hourly read costs no GitHub allowance; with github-secrets it
# lacks the one permission and reads GitHub's run lists instead.
PLANNER_WATCH = {"planner-watch.yml": "watch"}
PLANNER_WATCH_PERMISSION = """\
      # accounts.source: broker. Reading the control repository's kept runs
      # from the session store (when the planner last finished a cycle, when
      # its wake-up job last succeeded): one identity token (OIDC) made out
      # to the broker, which checks that it is this job's (planner-watch.yml,
      # the default branch, no environment) and answers that one read. Nothing
      # else comes of it: no write, no ticket, no feed, no account's token.
      id-token: write
"""
_PLANNER_WATCH_AFTER = "      issues: write\n"
# Each workflow whose one job takes one permission more with the broker:
# {file: (its job, the permission's lines, the line they follow)}.
ONE_GRANT = {"heartbeat.yml": ("beat", WAKE_PERMISSION, _WAKE_AFTER),
             "planner-watch.yml": ("watch", PLANNER_WATCH_PERMISSION, _PLANNER_WATCH_AFTER)}

# Per workflow file: the job that, with the broker, tells the session store
# what the fleet did (sessions-tick.yml; docs/sessions.md, "The session
# store's run"). In both forms the job is there and runs the same step;
# with github-secrets it lacks the one permission (and its `if` asks for a
# broker), so it asks nothing.
SESSIONS = {"sessions-tick.yml": "sessions"}
SESSIONS_PERMISSION = """\
      # accounts.source: broker. For the one step, "Tell the session store
      # what the fleet did": it asks GitHub for identity tokens (OIDC) made
      # out to the account broker, which checks that each is this job's
      # (sessions-tick.yml, the default branch, no environment) and relays
      # its events, its held question and its comments that steer to the
      # session store, and answers the trackers' index and the calendar: the
      # session step's routes, and nothing else. No ticket, no feed, no
      # lead's request, no tracker item, no account's token. This job may
      # have the permission because it runs no model, holds no App key or
      # secret, and has nothing of a target repository on its machine.
      id-token: write
"""
_SESSIONS_AFTER = "      actions: read\n"

MIRROR_PERMISSION = """\
      # accounts.source: broker. For eight steps, "Fetch the lead's
      # requests", "Fetch the ready tracker items", "File what was asked of
      # the lead", "File the tracker items", "Mirror the status feed into the lab", "Tell the lead what
      # became of its requests", "Tell the trackers what the ghosts did" and
      # "Write the ledgers to the lab":
      # each asks GitHub for an identity token (OIDC) made
      # out to the account broker, which takes this job's status feed, hands it
      # this business's pending requests of the lead and its trackers' ready
      # items, takes their outcomes for it, tells each tracker what the
      # tick says (it holds the trackers' tokens; this job never sees them),
      # and keeps the ledger lines this job wrote in the session store.
      # Nothing else comes of it: the broker
      # gives this job's identity no ticket and no account's token (its
      # workflow file and its environment are not a ticket job's). This job
      # may have the permission because it runs no model and has nothing of
      # a target repository on its machine; a job that does either never
      # gets it (docs/security.md, "The account broker").
      id-token: write
"""
MIRROR_STEP = """\
      # accounts.source: broker. The feed again, for screens inside the lab
      # that hold no GitHub credential: the file the step above left (what
      # this tick built; no issue is read back, and this step holds no
      # GitHub token), posted to the account broker, which checks the
      # identity token GitHub signs for this job (docs/status-feed.md, "The
      # mirror in the lab"). A display: whatever goes wrong is a warning on
      # the run, and never a failed tick; two requests, two minutes at most.
      - name: Mirror the status feed into the lab
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/feed_mirror.py "$RUNNER_TEMP/feed.json"

"""
LEDGERS_DIRECT_STEP = """\
      # accounts.source: broker. Every ledger line this job wrote as a
      # comment (Act, the Status step, what Plan cost; each noted in the
      # job's file LEDGER_DIRECT_FILE), written to the session store too, as
      # direct lines (docs/sessions.md, "Lines the engine writes here
      # itself"). The shadow: no reader takes them yet; the session store's
      # run compares them with the comments. This step holds no token of
      # any kind and shows the broker the identity token GitHub signs for
      # this job. Never a failed tick; two minutes at most.
      - name: Write the ledgers to the lab
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/ledgers_direct.py send

"""
LEDGER_SOURCES_STEP = """\
      # accounts.source: broker. Where the ledgers business.yml names in
      # `ledger_sources` are written from now (docs/sessions.md, "The store as
      # the ledgers' record"): one step a tick towards what it says, and
      # nothing while it names none. After this job's own lines. The identity
      # token GitHub signs for this job, no other. Never a failed tick.
      - name: Move the ledgers the configuration names
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/ledger_sources.py move "$RUNNER_TEMP/ledgers.json"

"""
SESSIONS_STEP = """\
      # accounts.source: broker. What the session store needs of this tick
      # (right after the feed it reads, before the tracker steps: 2026-12-12 a
      # job cut short in those never kept it, the store's ledger copy went
      # stale, and the next Plan read everything from GitHub and ran long)
      # (docs/sessions.md, "The session store's run"): the plan's keys the
      # store's events are made from, the whole feed and the word `by`, in
      # one file this step writes from the two the steps above left. The
      # next step keeps it a day as this run's artifact `sessions-input`;
      # sessions-tick.yml reads it from tick runs it checked. Never a failed
      # tick; a minute at most.
      - name: Keep what the session store needs
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 1
        env:
          # Whether this tick's Act went through, for the store's fleet row (`skipped`: nothing to do).
          ACT_OUTCOME: ${{ steps.act.outcome }}
        run: python3 scripts/session_tick.py --keep "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/feed.json" "$RUNNER_TEMP"

      # accounts.source: broker. The file above, out of this job: a file it
      # wrote itself, and nothing comes back in. Kept a day.
      - name: Upload what the session store needs
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: sessions-input
          path: ${{ runner.temp }}/sessions-input.json
          retention-days: 1
          if-no-files-found: ignore
          overwrite: true

      # accounts.source: broker. Starts the session store's run
      # (sessions-tick.yml) with this tick's run id, by this workflow's own
      # token, and ends: the tick does not wait for it, and the next tick
      # is not queued behind it. A ring that is lost costs time, never an
      # event: the next ring, or that workflow's schedule, covers this tick
      # from the store's cursor. That run also copies the ledgers anew: a tick
      # whose Plan did not go through starts one only when a copy this tick
      # fetched is too old for a work run, and none is under way. Never a
      # failed tick; a minute at most.
      - name: Start the session store's run
        if: (!cancelled()) && steps.turn.outputs.turn == 'yes' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 1
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          CONTROL_TOKEN: ${{ github.token }}
          TICK_LEDGERS: ${{ runner.temp }}/ledgers.json
          TICK_PLANNED: ${{ steps.plan.outcome == 'success' }}
        run: python3 scripts/session_tick.py --ring

"""
LEAD_REPORT_STEP = """\
      # accounts.source: broker. What became of the lead's requests (the
      # plan's answers and what Act did), back to the account broker, which
      # then drops them from its pending list and tells the lead. Without
      # it the requests stay pending and the next tick answers them from the
      # Lead ledger. Never a failed tick; two minutes at most.
      - name: Tell the lead what became of its requests
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/lead_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/lead-results.json"

"""
TICKETS_REPORT_STEP = PLANE_REPORT_STEP = """\
      # accounts.source: broker, and tickets.plane or tickets.linear in
      # business.yml. What the tick tells each tracker (where each item a
      # ghost took stands, refusals, the items Act filed), sent to the
      # account broker, which holds the tracker's token and posts it. Each
      # update is keyed, so one sent again costs nothing. A tracker that
      # business.yml does not name is told nothing. Never a failed tick;
      # five minutes at most.
      - name: Tell the trackers what the ghosts did
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 5
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/tickets_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"

"""
REOPEN_STEP = """\
      # A repository whose home became the lab forge (projects.yml `home`): its
      # open tickets are opened again there, once, and who wrote what is kept
      # in the session store (docs/how-it-works.md, "When a repository moves").
      # Last, so a long part of it costs this tick nothing else; the next tick
      # goes on where it stopped. It reads GitHub with the tick's read-only
      # token and writes through the account broker, by the identity token
      # GitHub signs for this job. With no such repository it ends at once.
      - name: Open the tickets of a repository that moved
        if: (!cancelled()) && steps.plan.outcome == 'success' && steps.turn.outputs.turn == 'yes' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 10
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          GH_TOKEN: ${{ vars.AGENT_APP == 'none' && github.token || steps.read-token.outputs.token }}
        run: python3 scripts/reopen.py

"""
TRACKER_CREATE_STEP = """\
      # accounts.source: broker, and tickets.plane or tickets.linear in
      # business.yml. The items for the company's tracker (docs/tickets.md,
      # "Creating items"): the ones Act wrote down in the Tracker ledger this
      # tick, and the ledger's recent ones again, sent to the account broker,
      # which holds the tracker's token and creates each once, by its key.
      # This step holds no token of any kind and shows the broker the
      # identity token GitHub signs for this job. Never a failed tick; five
      # minutes at most.
      - name: File the tracker items
        if: (!cancelled()) && steps.plan.outcome == 'success' && steps.turn.outputs.turn == 'yes' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 5
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/tickets_tick.py create "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"

"""
HOMES_STEP = """\
      # accounts.source: broker. Where projects.yml says each repository
      # lives, GitHub or the lab's forge (docs/security.md, "Where a
      # repository lives"): the account broker has no checkout, and gives a
      # run its repository at that place alone. Before anything this tick
      # starts. The identity token GitHub signs for this job, and nothing
      # else. Never a failed tick; two minutes at most.
      - name: Tell the broker where the repositories live
        if: inputs.way_back == '' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/lead_tick.py homes

"""
TURN_STEP = """\
      # accounts.source: broker. Is this still the tick that counts
      # (docs/security.md, "Whose tick counts")? A business that moves to
      # the lab's forge has a tick there too, and only one may act. Asked
      # before any token that writes is minted, with the identity token
      # GitHub signs for this job and nothing else. The steps that change or
      # start something run only on its yes; what a broker that does not answer means is
      # business.yml `github_tick`. Asked after a Plan that failed too: the last
      # step may start the session store's run. Never a failed tick.
      - name: Ask whether this tick still counts
        id: turn
        if: inputs.way_back == '' && (!cancelled())
        continue-on-error: true
        timeout-minutes: 4
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/tick_turn.py

"""
LEAD_FETCH_STEP = """\
      # accounts.source: broker. The start requests the lead left with the
      # account broker (docs/lead.md), for the plan to decide by policy.yml.
      # This step holds no GitHub token; it shows the broker the identity
      # token GitHub signs for this job, as the mirror step does. A broker
      # without the lead's routes, or one that does not answer, is one
      # warning and no request: never a failed tick; two minutes at most.
      - name: Fetch the lead's requests
        if: inputs.way_back == '' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/lead_tick.py fetch "$RUNNER_TEMP/lead.json"

"""
ANSWERS_FETCH_STEP = """\
      # accounts.source: broker, with the incremental Plan in `shadow` or `on`
      # (business.yml plan.incremental, or the variable over it; the script
      # asks). The engine branches' pull request events from the lab's bus,
      # which judge the pull request reads' shadow (plan-bus-in.json); and in
      # `on` (or with plan.incremental_pulls `on`), the answers the last ticks
      # kept in the lab (docs/how-it-works.md, "The incremental Plan"), which
      # Plan takes only when nothing of them moved since. They
      # hold the company's issue text: files beside the plan, never an
      # artifact; the last step removes them. No token of any kind; the
      # identity token GitHub signs for this job. Never a failed tick; two
      # minutes at most.
      - name: Fetch the kept answers from the lab
        if: inputs.way_back == '' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          AGENTS_PLAN_INCREMENTAL: ${{ vars.AGENTS_PLAN_INCREMENTAL }}
        run: python3 scripts/plan_answers.py fetch "$RUNNER_TEMP/plan-answers-in.json"

"""
ANSWERS_KEEP_STEP = """\
      # accounts.source: broker. The answers Plan read this tick (it leaves
      # them in `shadow` and `on` only), to the lab for the next tick (and
      # nowhere else); the step removes the file. Never a failed tick; two
      # minutes at most.
      - name: Keep the answers in the lab
        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 2
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
        run: python3 scripts/plan_answers.py keep "$RUNNER_TEMP/plan-answers.json"

"""
# The trackers' items and the ledgers, side by side in one step (scripts/fetch_before_plan.py): one piece of the broker form.
TICKETS_FETCH_STEP = PLANE_FETCH_STEP = LEDGERS_FETCH_STEP = """\
      # accounts.source: broker. Two fetches for the plan, side by side
      # (scripts/fetch_before_plan.py; they ran one after the other until
      # 2026-12-24, 100 to 160 s of every round before Plan):
      # - the ready items of the business's trackers, Plane's and Linear's
      #   (scripts/tickets_tick.py fetch, docs/tickets.md), with tickets.plane
      #   or tickets.linear in business.yml; the account broker holds each
      #   tracker's token and asks it; a tracker business.yml does not name is
      #   not asked;
      # - the ledgers' lines the session store holds (scripts/ledgers_fetch.py,
      #   docs/sessions.md, "The ledgers in the store"), and its last complete
      #   copy of each one's issues: Plan reads the store's lines up to that
      #   copy and only the newer comments from GitHub, or a whole ledger from
      #   GitHub when its part is missing or its copy is not current; up to
      #   150 s of waiting for a broker that is restarting (LEDGERS_WAIT_SECONDS).
      # This step holds no token of any kind and shows the broker the identity
      # token GitHub signs for this job. Never a failed tick; five minutes at
      # most, each fetch stopped after 270 s and Plan does without it.
      - name: Fetch the ready tracker items and the ledgers from the lab
        if: inputs.way_back == '' && vars.AGENT_BROKER_URL != ''
        continue-on-error: true
        timeout-minutes: 5
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          LEDGERS_WAIT_SECONDS: "150"
        run: python3 scripts/fetch_before_plan.py "$RUNNER_TEMP"

"""
# Where the pieces go in the job: the permission after the last one the job
# has in both forms; the mirror's and the report's steps before the job's
# last step (the session store's first, right after the Status issue's
# feed); the fetch before the read token is minted, that is before the
# plan.
_MIRROR_AFTER = "      issues: write\n"
_MIRROR_BEFORE = "      - name: Remove the plan and the feed\n"
_FETCH_BEFORE = ("      # Every repository the App is installed on, read-only. Used to plan,\n      # never to change anything.\n"
                 "      - name: Mint a read-only token for the organisation\n")
# The lead's jobs (docs/lead.md, "Jobs: the schedule kind"): with the broker
# there is a lead, and the tick's job writes to this repository for it. The
# one line the broker form swaps in the tick's job (secrets form, broker form).
LEAD_WRITE_PERMISSION = """\
      # accounts.source: broker. For the lead's jobs only (docs/lead.md,
      # "Jobs: the schedule kind"): Act commits the file of a job VECTOR
      # drafted on a branch `schedule-draft/<id>-<request>` of this
      # repository and opens its pull request, and merges it only on the
      # owner's signed yes to that exact file (scripts/act.py
      # draft_schedule, merge_schedule). The file is made by code from the
      # lead's edit and checked before it is committed; this job runs no
      # model (docs/security.md, "Jobs VECTOR drafts").
      contents: write
      pull-requests: write
"""
# The steps that act wait for the yes of TURN_STEP, which only the broker's form has.
_TURN_YES = " && steps.turn.outputs.turn == 'yes'"
_STATUS_IF = "      - name: Update the Status issue\n        if: (!cancelled()) && steps.plan.outcome == 'success'"
_TICK_SWAPS = (("      contents: read\n", LEAD_WRITE_PERMISSION),
               ("        if: steps.plan.outputs.write_repos != '' && vars.AGENT_APP", f"        if: steps.plan.outputs.write_repos != ''{_TURN_YES} && vars.AGENT_APP"),
               ("        if: steps.plan.outputs.actions != '0'\n", f"        if: steps.plan.outputs.actions != '0'{_TURN_YES}\n"),
               (_STATUS_IF + "\n", _STATUS_IF + _TURN_YES + "\n"))
# (anchor, piece, after?) for each piece the broker form adds to the tick's job.
_CREATE_BEFORE = "      # The Status issue here: what the fleet is doing, for every screen\n"
_TURN_BEFORE = "      # Only when the plan changes something, and only for the repositories it\n"
_TICK_PIECES = ((_MIRROR_AFTER, MIRROR_PERMISSION, True), (_FETCH_BEFORE, HOMES_STEP + LEAD_FETCH_STEP + PLANE_FETCH_STEP + ANSWERS_FETCH_STEP, False),
                (_TURN_BEFORE, TURN_STEP, False), (_CREATE_BEFORE, TRACKER_CREATE_STEP, False),
                (_MIRROR_BEFORE, LEDGERS_DIRECT_STEP + LEDGER_SOURCES_STEP + SESSIONS_STEP + ANSWERS_KEEP_STEP + MIRROR_STEP + LEAD_REPORT_STEP + PLANE_REPORT_STEP + REOPEN_STEP, False))

SECRET_ENVIRONMENT = """\
    # accounts.source: github-secrets. One environment per Claude subscription,
    # holding exactly one secret, that account's token. The App key and every
    # other secret live elsewhere and are never sent to this job.
    environment: agent-account-${{ inputs.account }}
"""
BROKER_STEP = """\
      # accounts.source: broker. This job's one-time ticket (the `@TICKET@` job
      # got it; no model ran there) is exchanged at the account broker in the
      # lab for this account's Claude token. The ticket is masked first and is
      # spent by this; the token is masked before anything else and goes to
      # the next step only. No answer, or a refusal, ends the job here.
      - name: Exchange this job's ticket at the account broker
        id: account
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          # The sealed file's hash, which the ticket job announced: never the ticket.
          ACCOUNT_TICKET_SHA256: ${{ needs.@TICKET@.outputs.ticket_sha256 }}
        run: python3 "$RUNNER_TEMP/@AREA@/control/scripts/account_token.py"

"""
BROKER_TOKEN = "          CLAUDE_CODE_OAUTH_TOKEN: ${{ steps.account.outputs.token }}\n"
SECRET_TOKEN = "          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}\n"
# With the broker, a scheduled job's model step may be given the model
# gateway's key instead (`model: local`); with GitHub secrets there is none,
# and a local job says so and runs nothing.
GATEWAY_KEY = """\
          # A `model: local` job: the model gateway's key the broker gave for
          # its `schedule-local` ticket, in place of a Claude token; a model
          # trial's comes from its second ticket.
          SCHEDULE_GATEWAY_KEY: ${{ steps.account.outputs.gateway_key || steps.account_local.outputs.gateway_key }}
"""
# A model trial (docs/schedules.md, "A model trial") of a scheduled job runs
# its prompt on Claude and on the gateway's models in one job, so it needs
# both: the ticket job asks for a second ticket (`schedule-local`, which the
# broker's configuration lists for schedule.yml), and the model job exchanges
# it in a second step. A doctor's lab-model reads (prepare output `lab_key`,
# docs/shift-doctor.md) take the same two steps; nothing else does.
TRIAL_PURPOSE = "schedule"
TRIAL_OUTPUT = "      ticket_local: ${{ steps.ticket_local.outputs.ticket }}\n"
TRIAL_TICKET_STEP = """\
      # A model trial, or a doctor's lab-model reads: a second ticket, for the
      # model gateway's key.
      - name: Get the trial's second ticket from the account broker
        id: ticket_local
        if: inputs.trial != '' || needs.prepare.outputs.lab_key == 'true'
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          TICKET_PURPOSE: schedule-local
        run: python3 scripts/account_ticket.py

"""
TRIAL_EXCHANGE_STEP = """\
      # A model trial, or a doctor's lab-model reads: the second ticket, exchanged for the gateway's key.
      - name: Exchange the trial's second ticket for the gateway's key
        id: account_local
        if: (inputs.trial != '' || needs.prepare.outputs.lab_key == 'true') && needs.@TICKET@.outputs.ticket_local != ''
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          ACCOUNT_TICKET_SLOT: ticket_local
          ACCOUNT_TICKET_SHA256: ${{ needs.@TICKET@.outputs.ticket_sha256 }}
        run: python3 "$RUNNER_TEMP/@AREA@/control/scripts/account_token.py"

"""
_GATEWAY_FLAG = "          SCHEDULE_MODEL: "
# A work run's model step, which may run on GPT: the gateway's key the broker
# gave for an `author-gpt` ticket, beside the Claude token line.
_WORK_FLAG = "          WORK_FAMILY: "
WORK_GATEWAY_KEY = """\
          # A run on GPT or the lab's model (input `family: gpt` or `lab`): the
          # model gateway's key the broker gave for its `author-gpt` or
          # `author-local` ticket, in place of a Claude token.
          WORK_GATEWAY_KEY: ${{ steps.account.outputs.gateway_key }}
"""


# The bench's model step (docs/bench.md): the business's lab-only key the
# broker gave for its `bench` ticket; it runs nothing without it.
_BENCH_FLAG = '/control/scripts/bench.py" run'
BENCH_GATEWAY_KEY = """\
          # The business's lab-only key the broker gave for the `bench`
          # ticket: the lab's own models, no subscription.
          BENCH_GATEWAY_KEY: ${{ steps.account.outputs.gateway_key }}
"""


def _gateway_line(block: str) -> str:
    """The gateway key's line a model step gets beside its token line: the
    scheduled job's, a work run's, the bench's, or none."""
    if _GATEWAY_FLAG in block:
        return GATEWAY_KEY
    if _WORK_FLAG in block:
        return WORK_GATEWAY_KEY
    if _BENCH_FLAG in block:
        return BENCH_GATEWAY_KEY
    return ""
TICKET_JOB = """\
  # accounts.source: broker. Gets the one-time ticket that the `@MODEL@` job
  # exchanges for its account's Claude token. No model runs here, and nothing
  # of a target repository is on this machine: only this repository's own
  # scripts, checked out at the commit this run was started on. This is the
  # only kind of job that may ask GitHub for an identity token (OIDC): a job
  # that can ask for one can ask for one made out to anybody, so a model's
  # job must never be able to. The environment holds no secret; it puts the
  # account's number into the identity token, which is where the broker
  # reads it. docs/security.md, "The account broker".
  @TICKET@:
    name: Ticket (@PURPOSE@)
    needs: @NEEDS@
    if: @CONDITION@
    runs-on: @RUNNER@
    environment: agent-account-${{ inputs.account }}
    timeout-minutes: 10
    permissions:
      # Checking out this repository's scripts.
      contents: read
      # Asking GitHub for the identity token the broker checks.
      id-token: write
    # Never the ticket itself: a job output is printed in the `env:` of the
    # step that takes it. The ticket goes in this job's sealed file
    # (agentlib/sealed.py), handed on as an artifact of this run; these are
    # its id and hash (docs/security.md, "Nothing sensitive in a step's env").
    outputs:
      ticket: ${{ steps.upload_sealed.outputs.artifact-id }}
@SHAOUT@@TRIALOUT@    defaults:
      run:
        shell: bash
    steps:
      - name: Check out this repository
@CHECKOUT@
        with:
          persist-credentials: false

      # Looks only. Nothing is installed on a machine that can ask for
      # identity tokens; the next step needs Python's standard library alone.
      - name: Check the runner
        run: bash scripts/ensure-runner.sh --check-only

      - name: Get a one-time ticket from the account broker
        id: ticket
        env:
          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}
          TICKET_PURPOSE: @ASK@
@EGRESS@        run: python3 scripts/account_ticket.py

@TRIALSTEP@@SEAL@"""

# A ticket job's last step: its sealed file (the ticket, and a trial's
# second), as an artifact of this run kept a day. The model's job fetches it
# by id and its exchange step checks the hash this job announced.
SEAL_STEP = """\
      # The ticket goes on as a file of this run, never as a job output
      # (docs/security.md, "Nothing sensitive in a step's env").
      - name: Hand the ticket on
        id: upload_sealed
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: sealed-@TICKET@-${{ steps.ticket.outputs.suffix }}
          path: ${{ runner.temp }}/sealed-out/sealed.json
          retention-days: 1
          if-no-files-found: error

"""
SHA_OUTPUT = "      ticket_sha256: ${{ steps.ticket.outputs.ticket_sha256 }}\n"
TRIAL_SHA_OUTPUT = "      ticket_sha256: ${{ steps.ticket_local.outputs.ticket_sha256 || steps.ticket.outputs.ticket_sha256 }}\n"
# The model's job: the ticket job's sealed file, by id, before the exchange.
FETCH_STEP = """\
      # accounts.source: broker. The ticket job's sealed file, by the id it
      # announced: the ticket never comes through a step's env, which GitHub
      # prints in the log (docs/security.md, "Nothing sensitive in a step's env").
      - name: Fetch this job's ticket
        id: ticket_in
        uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          artifact-ids: ${{ needs.@TICKET@.outputs.ticket }}
          path: ${{ runner.temp }}/sealed-ticket

"""

_AREA = r"[a-z][a-z-]{0,40}"
_SCRIPT_RE = re.compile(rf'"\$RUNNER_TEMP/({_AREA})/control/scripts/')
_CHECKOUT_RE = re.compile(r"(?m)^        uses: actions/checkout@[0-9a-f]{40}[^\n]*$")
_NEEDS_RE = re.compile(r"(?m)^    needs: (.+)\n")
_IF_RE = re.compile(r"(?m)^    if: (.+)\n")
_RUNNER_RE = re.compile(r"(?m)^    runs-on: (.+)\n")
# A model job may name the business's shell pool first (the repository
# variable AGENT_SHELL: the lab's docs/egress-proxy.md). Its ticket job never
# does: it stays on the lane, where its checkout is not seen by the egress
# proxy, and runs exactly where the model job would without a shell pool.
SHELL_PREFIX = "${{ vars.AGENT_SHELL || "
# The author's model job: the prepare job's choice of the shell pool's labels
# (the repository's size and architecture; scripts/agentlib/lanes.py).
SHELL_ANY_PREFIX = "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || "
# The purpose whose ticket names the run's repository and issue, for its
# egress grant, when the business has a shell pool (scripts/account_ticket.py).
EGRESS_PURPOSES = ("author",)
EGRESS_LINES = ("          # With the shell pool, the ticket names the run's repository and\n"
                "          # issue too, for its egress grant (scripts/account_ticket.py).\n"
                "          # The label the model's job asks for, as its runs-on chooses it.\n"
                "          EGRESS_TARGET: ${{ needs.prepare.outputs.shell || vars.AGENT_SHELL }}\n"
                "          RUN_OPEN_WEB: ${{ needs.prepare.outputs.open_web }}\n"
                "          RUN_COMPANY_READS: ${{ needs.prepare.outputs.company_reads }}\n"
                "          RUN_WORDS: ${{ needs.prepare.outputs.run_words }}\n")
# The desk's ticket names the call's session, which the prepare job made in
# the same run (docs/desk.md; scripts/account_ticket.py `desk_anchor`).
ANCHOR_LINES = {"desk": ("          # The call's session: its page, which the prepare job made.\n"
                         "          DESK_SESSION_ANCHOR: ${{ needs.prepare.outputs.anchor }}\n"
                         "          # A start from the app: the request prepare checked, which the broker spends here, once.\n"
                         "          DESK_REQUEST_ID: ${{ needs.prepare.outputs.request_id }}\n"),
                "schedule": ("          # Only these of the business's Google accounts for the run's session grant (the schedule's `google:`).\n"
                             "          GOOGLE_ACCOUNTS: ${{ needs.prepare.outputs.google_accounts }}\n"
                             "          # Used only when the dispatch names no `session_anchor` (a hand run): the job's own issue.\n"
                             "          SCHEDULE_SESSION_ANCHOR: ${{ needs.prepare.outputs.session_anchor }}\n")}


# VECTOR's desk (docs/desk.md): its model job runs on the lane's desk pool,
# its ticket job on the lane itself.
DESK_RUNNER, LANE_RUNNER = "${{ vars.AGENT_DESK }}", "${{ vars.AGENT_LANE }}"


def lane_runner(runner: str) -> str:
    """The runner a ticket job runs on: its model job's, without the shell
    pool or the desk pool."""
    for prefix in (SHELL_ANY_PREFIX, SHELL_PREFIX):
        if runner.startswith(prefix) and runner.endswith(" }}"):
            return "${{ " + runner[len(prefix):]
    if runner == DESK_RUNNER:
        return LANE_RUNNER
    return runner


class FormError(ValueError):
    pass


def _code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


# The public repository's own release workflow (scripts/public_tree.py PUBLIC_OWN):
# never the engine's, held here to its one form.
PUBLIC_RELEASE = "public-release.yml"


def _span(text: str, name: str) -> tuple[int, int] | None:
    """Where job `name` is: from the comment right above its header to the
    comment right above the next job's (or the end)."""
    lines = text.splitlines(keepends=True)
    try:
        jobs_at = lines.index("jobs:\n")
    except ValueError:
        raise FormError("no `jobs:`") from None
    headers = [i for i in range(jobs_at + 1, len(lines)) if re.fullmatch(r"  [A-Za-z0-9_-]+:[ \t]*\n", lines[i])]
    here = next((i for i in headers if lines[i].strip() == f"{name}:"), None)
    if here is None:
        return None

    def above(index: int) -> int:
        while index > jobs_at + 1 and lines[index - 1].startswith("  #"):
            index -= 1
        return index

    later = [i for i in headers if i > here]
    start, end = above(here), above(later[0]) if later else len(lines)
    return sum(map(len, lines[:start])), sum(map(len, lines[:end]))


def _one(pattern: re.Pattern, block: str, what: str) -> re.Match:
    found = pattern.search(block)
    if found is None:
        raise FormError(f"a model job has no `{what}` line")
    return found


def _names(value: str) -> list[str]:
    value = value.strip()
    names = [n.strip() for n in value[1:-1].split(",")] if value.startswith("[") and value.endswith("]") else [value]
    if not names or any(not re.fullmatch(r"[A-Za-z0-9_-]+", n) for n in names):
        raise FormError("a `needs:` line that is neither a name nor a list of names")
    return names


def _needs_line(names: list[str]) -> str:
    return f"    needs: {names[0]}\n" if len(names) == 1 else f"    needs: [{', '.join(names)}]\n"


REVIEW_ONLY_SKIP = " && needs.prepare.outputs.review_only != 'true'"
REVIEW_ONLY_PREFIX = "always() && !cancelled() && "


def _suffix(ticket: str, review_only: bool = False) -> str:
    if review_only:
        return f" && (needs.prepare.outputs.review_only == 'true' || (needs.{ticket}.result == 'success' && needs.{ticket}.outputs.ticket != ''))"
    return f" && needs.{ticket}.result == 'success' && needs.{ticket}.outputs.ticket != ''"


def _ticket_job(text: str, model: str, ticket: str, purpose: str, needs: list[str], condition: str, runner: str) -> str:
    checkout = _CHECKOUT_RE.search(text)
    if checkout is None:
        raise FormError("no pinned actions/checkout to copy for the ticket job")
    values = {"TICKET": ticket, "MODEL": model, "PURPOSE": purpose, "ASK": ASKED.get(purpose, purpose), "NEEDS": _needs_line(needs)[len("    needs: "):-1], "CONDITION": condition,
              "RUNNER": lane_runner(runner), "CHECKOUT": checkout.group(0), "EGRESS": (EGRESS_LINES if purpose in EGRESS_PURPOSES else "") + ANCHOR_LINES.get(purpose, ""),
              "TRIALOUT": TRIAL_OUTPUT if purpose == TRIAL_PURPOSE else "", "TRIALSTEP": TRIAL_TICKET_STEP if purpose == TRIAL_PURPOSE else "",
              "SHAOUT": TRIAL_SHA_OUTPUT if purpose == TRIAL_PURPOSE else SHA_OUTPUT, "SEAL": SEAL_STEP.replace("@TICKET@", ticket)}
    return re.sub(r"@([A-Z]+)@", lambda found: values[found.group(1)], TICKET_JOB)


def _broker_step(ticket: str, area: str, trial: bool = False, review_only: bool = False) -> str:
    step = (FETCH_STEP + BROKER_STEP + (TRIAL_EXCHANGE_STEP if trial else "")).replace("@TICKET@", ticket).replace("@AREA@", area)
    if review_only:
        for name in ("ticket_in", "account"):
            step = step.replace(f"        id: {name}\n", f"        id: {name}\n        if: needs.prepare.outputs.review_only != 'true'\n", 1)
    return step


def _model_to_broker(block: str, ticket: str, review_only: bool = False) -> str:
    needs, condition = _one(_NEEDS_RE, block, "needs"), _one(_IF_RE, block, "if")
    block = block.replace(needs.group(0), f"    needs: [{', '.join(_names(needs.group(1)) + [ticket])}]\n", 1)
    block = block.replace(condition.group(0), f"    if: {REVIEW_ONLY_PREFIX if review_only else ''}{condition.group(1)}{_suffix(ticket, review_only)}\n", 1)
    if block.count(SECRET_ENVIRONMENT) != 1 or block.count(SECRET_TOKEN) != 1:
        raise FormError("a model job is not in the github-secrets form")
    block = block.replace(SECRET_ENVIRONMENT, "", 1)
    lines = block.splitlines(keepends=True)
    at = lines.index(SECRET_TOKEN)
    # The step this line belongs to, and the comment right above it: the
    # broker's step goes in front of both.
    start = at
    while start >= 0 and not lines[start].startswith("      - "):
        start -= 1
    if start < 0:
        raise FormError("the token line is not inside a step")
    while start > 0 and lines[start - 1].startswith("      #"):
        start -= 1
    area = next((m.group(1) for later in lines[at:at + 4] for m in [_SCRIPT_RE.search(later)] if m), None)
    if area is None:
        raise FormError("the step that runs the model does not run a script from the prepared archive")
    lines[at] = BROKER_TOKEN + _gateway_line(block)
    lines[start:start] = [_broker_step(ticket, area, _GATEWAY_FLAG in block, review_only)]
    return "".join(lines)


def _model_to_secrets(block: str, ticket: str, review_only: bool = False) -> str:
    needs, condition, runner = _one(_NEEDS_RE, block, "needs"), _one(_IF_RE, block, "if"), _one(_RUNNER_RE, block, "runs-on")
    names = _names(needs.group(1))
    if names[-1] != ticket or len(names) < 2 or not condition.group(1).endswith(_suffix(ticket, review_only)):
        raise FormError("a model job does not wait for its ticket job")
    block = block.replace(needs.group(0), _needs_line(names[:-1]), 1)
    restored = condition.group(1)[:-len(_suffix(ticket, review_only))]
    if review_only:
        if not restored.startswith(REVIEW_ONLY_PREFIX):
            raise FormError("review-only agent lacks explicit skipped-ticket handling")
        restored = restored[len(REVIEW_ONLY_PREFIX):]
    block = block.replace(condition.group(0), f"    if: {restored}\n", 1)
    block = block.replace(runner.group(0), runner.group(0) + SECRET_ENVIRONMENT, 1)
    step = re.compile(re.escape(_broker_step(ticket, "@AREA@", _GATEWAY_FLAG in block, review_only)).replace("@AREA@", f"({_AREA})"))
    gateway = _gateway_line(block)
    if len(step.findall(block)) != 1 or block.count(BROKER_TOKEN) != 1 or (gateway and block.count(gateway) != 1):
        raise FormError("a model job is not in the broker form")
    return step.sub("", block).replace(BROKER_TOKEN + gateway, SECRET_TOKEN) if gateway else step.sub("", block).replace(BROKER_TOKEN, SECRET_TOKEN)


def _mirror_block(text: str, name: str) -> tuple[int, int, str]:
    span = _span(text, MIRROR[name])
    if span is None:
        raise FormError(f"job `{MIRROR[name]}` is missing")
    return span[0], span[1], text[span[0]:span[1]]


def _joined(anchor: str, piece: str, after: bool) -> str:
    return anchor + piece if after else piece + anchor


def _mirror_to_broker(text: str, name: str) -> str:
    start, end, block = _mirror_block(text, name)
    if any(piece in block for _anchor, piece, _after in _TICK_PIECES) or any(piece in block for _anchor, piece in _TICK_SWAPS):
        raise FormError("the broker's pieces of the tick are already there")
    if any(block.count(anchor) != 1 for anchor, _piece, _after in _TICK_PIECES) or any(block.count(anchor) != 1 for anchor, _piece in _TICK_SWAPS):
        raise FormError("the tick's job has no place for the broker's pieces")
    for anchor, piece, after in _TICK_PIECES:
        block = block.replace(anchor, _joined(anchor, piece, after), 1)
    for anchor, piece in _TICK_SWAPS:
        block = block.replace(anchor, piece, 1)
    return text[:start] + block + text[end:]


def _mirror_to_secrets(text: str, name: str) -> str:
    start, end, block = _mirror_block(text, name)
    if (any(block.count(_joined(anchor, piece, after)) != 1 for anchor, piece, after in _TICK_PIECES)
            or any(block.count(piece) != 1 for _anchor, piece in _TICK_SWAPS)):
        raise FormError("the broker's pieces of the tick are not where scripts/account_source.py writes them")
    for anchor, piece, after in _TICK_PIECES:
        block = block.replace(_joined(anchor, piece, after), anchor, 1)
    for anchor, piece in _TICK_SWAPS:
        block = block.replace(piece, anchor, 1)
    return text[:start] + block + text[end:]


def _observe_block(text: str, name: str) -> tuple[int, int, str]:
    span = _span(text, OBSERVE[name])
    if span is None:
        raise FormError(f"job `{OBSERVE[name]}` is missing")
    return span[0], span[1], text[span[0]:span[1]]


def _observe_to_broker(text: str, name: str) -> str:
    if name not in OBSERVE:
        return text
    start, end, block = _observe_block(text, name)
    permission = OBSERVE_PERMISSIONS[name]
    if permission in block or block.count(_OBSERVE_AFTER) != 1:
        raise FormError(f"job `{OBSERVE[name]}` has the broker's permission already, or no place for it")
    return text[:start] + block.replace(_OBSERVE_AFTER, _OBSERVE_AFTER + permission, 1) + text[end:]


def _observe_to_secrets(text: str, name: str) -> str:
    if name not in OBSERVE:
        return text
    start, end, block = _observe_block(text, name)
    permission = OBSERVE_PERMISSIONS[name]
    if block.count(_OBSERVE_AFTER + permission) != 1:
        raise FormError(f"the broker's permission of job `{OBSERVE[name]}` is not where scripts/account_source.py writes it")
    return text[:start] + block.replace(_OBSERVE_AFTER + permission, _OBSERVE_AFTER, 1) + text[end:]


def _keep_to_broker(text: str, name: str) -> str:
    if name not in KEEP:
        return text
    span = _span(text, KEEP[name])
    if span is None:
        raise FormError(f"job `{KEEP[name]}` is missing")
    block = text[span[0]:span[1]]
    if KEEP_PERMISSION in block or block.count(_OBSERVE_AFTER) != 1:
        raise FormError(f"job `{KEEP[name]}` has the broker's permission already, or no place for it")
    return text[:span[0]] + block.replace(_OBSERVE_AFTER, _OBSERVE_AFTER + KEEP_PERMISSION, 1) + text[span[1]:]


def _keep_to_secrets(text: str, name: str) -> str:
    if name not in KEEP:
        return text
    span = _span(text, KEEP[name])
    if span is None:
        raise FormError(f"job `{KEEP[name]}` is missing")
    block = text[span[0]:span[1]]
    if block.count(_OBSERVE_AFTER + KEEP_PERMISSION) != 1:
        raise FormError(f"the broker's permission of job `{KEEP[name]}` is not where scripts/account_source.py writes it")
    return text[:span[0]] + block.replace(_OBSERVE_AFTER + KEEP_PERMISSION, _OBSERVE_AFTER, 1) + text[span[1]:]


def _wake_block(text: str, name: str) -> tuple[int, int, str]:
    job = ONE_GRANT[name][0]
    span = _span(text, job)
    if span is None:
        raise FormError(f"job `{job}` is missing")
    return span[0], span[1], text[span[0]:span[1]]


def _wake_to_broker(text: str, name: str) -> str:
    job, permission, after = ONE_GRANT[name]
    start, end, block = _wake_block(text, name)
    if permission in block or block.count(after) != 1:
        raise FormError(f"job `{job}` has the broker's permission already, or no place for it")
    return text[:start] + block.replace(after, after + permission, 1) + text[end:]


def _wake_to_secrets(text: str, name: str) -> str:
    job, permission, after = ONE_GRANT[name]
    start, end, block = _wake_block(text, name)
    if block.count(after + permission) != 1:
        raise FormError(f"the broker's permission of job `{job}` is not where scripts/account_source.py writes it")
    return text[:start] + block.replace(after + permission, after, 1) + text[end:]


def _sessions_block(text: str, name: str) -> tuple[int, int, str]:
    span = _span(text, SESSIONS[name])
    if span is None:
        raise FormError(f"job `{SESSIONS[name]}` is missing")
    return span[0], span[1], text[span[0]:span[1]]


def _sessions_to_broker(text: str, name: str) -> str:
    start, end, block = _sessions_block(text, name)
    if SESSIONS_PERMISSION in block or block.count(_SESSIONS_AFTER) != 1:
        raise FormError(f"job `{SESSIONS[name]}` has the broker's permission already, or no place for it")
    return text[:start] + block.replace(_SESSIONS_AFTER, _SESSIONS_AFTER + SESSIONS_PERMISSION, 1) + text[end:]


def _sessions_to_secrets(text: str, name: str) -> str:
    start, end, block = _sessions_block(text, name)
    if block.count(_SESSIONS_AFTER + SESSIONS_PERMISSION) != 1:
        raise FormError(f"the broker's permission of job `{SESSIONS[name]}` is not where scripts/account_source.py writes it")
    return text[:start] + block.replace(_SESSIONS_AFTER + SESSIONS_PERMISSION, _SESSIONS_AFTER, 1) + text[end:]


# desk.yml with the broker: its records job also asks for the run's pass (docs/security.md, "A run's pass"), and the runner
# sends a job every output of the jobs it needs. So the desk's job, which runs a model, does not need the records job: the
# ticket job hands it the name and hash of the records' sealed file. (plain, relayed, how often), in the order they stand.
DESK_RELAY = (
    ("      ticket_sha256: ${{ steps.ticket.outputs.ticket_sha256 }}\n",
     "      ticket_sha256: ${{ steps.ticket.outputs.ticket_sha256 }}\n"
     "      # The records job's sealed file, by name only. The desk's job takes it from here and never\n"
     "      # needs the records job itself, whose outputs open this run's pass (docs/security.md, \"A\n"
     "      # run's pass\"): the runner sends a job every output of the jobs it needs, and the desk runs a model.\n"
     "      records_id: ${{ needs.records.outputs.sealed_id }}\n"
     "      records_sha256: ${{ needs.records.outputs.sealed_sha256 }}\n", 1),
    ("    needs: [prepare, records, ticket]\n", "    needs: [prepare, ticket]\n", 1),
    (" && needs.records.result == 'success' && needs.ticket.result == 'success'", " && needs.ticket.result == 'success'", 1),
    ("        if: needs.records.result == 'success' && needs.records.outputs.sealed_id != ''\n", "        if: needs.ticket.result == 'success' && needs.ticket.outputs.records_id != ''\n", 2),
    ("          artifact-ids: ${{ needs.records.outputs.sealed_id }}\n", "          artifact-ids: ${{ needs.ticket.outputs.records_id }}\n", 1),
    ("          EXPECTED_SHA256: ${{ needs.records.outputs.sealed_sha256 }}\n", "          EXPECTED_SHA256: ${{ needs.ticket.outputs.records_sha256 }}\n", 1),
)


def _desk_relay(text: str, name: str, on: bool) -> str:
    if name != "desk.yml":
        return text
    for plain, relayed, times in DESK_RELAY:
        old, new = (plain, relayed) if on else (relayed, plain)
        if text.count(old) != times:
            raise FormError("the desk's job does not take the call records where scripts/account_source.py writes it")
        text = text.replace(old, new)
    return text


def _to_broker(text: str, name: str) -> str:
    if name in ONE_GRANT:
        return _wake_to_broker(text, name)
    if name in SESSIONS:
        return _sessions_to_broker(text, name)
    if name in MIRROR:
        return _mirror_to_broker(text, name)
    text = _lookup_to_broker(_reader_to_broker(_gate_to_broker(_keep_to_broker(_observe_to_broker(text, name), name), name), name), name)
    for model, ticket, purpose in SPECS.get(name, ()):
        span = _span(text, model)
        if span is None or _span(text, ticket) is not None:
            raise FormError(f"job `{model}` is missing, or `{ticket}` is already there")
        block = text[span[0]:span[1]]
        needs, condition, runner = _one(_NEEDS_RE, block, "needs"), _one(_IF_RE, block, "if"), _one(_RUNNER_RE, block, "runs-on")
        review_only = name == "work.yml" and model == "agent"
        # The ticket job waits for what its model job waits for, but never the
        # cache lookup (CACHE_LOOKUPS): the two run side by side.
        waits = [job for job in _names(needs.group(1)) if job != CACHE_LOOKUPS.get(name)]
        job = _ticket_job(text, model, ticket, purpose, waits, condition.group(1) + (REVIEW_ONLY_SKIP if review_only else ""), runner.group(1))
        text = text[:span[0]] + job + _model_to_broker(block, ticket, review_only) + text[span[1]:]
    return _desk_relay(text, name, True)


def _to_secrets(text: str, name: str) -> str:
    if name in ONE_GRANT:
        return _wake_to_secrets(text, name)
    if name in SESSIONS:
        return _sessions_to_secrets(text, name)
    if name in MIRROR:
        return _mirror_to_secrets(text, name)
    text = _desk_relay(text, name, False)
    text = _lookup_to_secrets(_reader_to_secrets(_gate_to_secrets(_keep_to_secrets(_observe_to_secrets(text, name), name), name), name), name)
    for model, ticket, _purpose in SPECS.get(name, ()):
        span = _span(text, ticket)
        if span is None:
            raise FormError(f"job `{ticket}` is missing")
        text = text[:span[0]] + text[span[1]:]
        span = _span(text, model)
        if span is None:
            raise FormError(f"job `{model}` is missing")
        text = text[:span[0]] + _model_to_secrets(text[span[0]:span[1]], ticket, name == "work.yml" and model == "agent") + text[span[1]:]
    return text


def form(text: str, name: str) -> str:
    """`broker`, `github-secrets`, or `none` for a workflow that is the same
    in both (no model job, and not the tick). Anything in between is an
    error: a file that is partly one and partly the other, a piece that was
    edited by hand, or a piece of either form outside the places this tool
    writes (an `id-token` grant in another job, the secret, a ticket, an
    account environment or the feed mirror's step somewhere else)."""
    specs = SPECS.get(name, ())
    count = len(specs)
    tickets = [_span(text, ticket) is not None for _model, ticket, _purpose in specs]
    nothing = dict.fromkeys(("id-token", "secrets.CLAUDE_CODE_OAUTH_TOKEN", "steps.account.outputs.token", "account_token.py", "account_ticket.py",
                             "environment: agent-account-", "ACCOUNT_TICKET", ".outputs.ticket", "feed_mirror.py", "session_tick.py", "lead_tick.py", "tickets_tick.py",
                             "ledgers_fetch.py", "ledgers_direct.py", "ledger_sources.py", "ACTIONS_ID_TOKEN", "fetch_before_plan.py"), 0)
    if name == PUBLIC_RELEASE:
        # The public repository's own release (docs/public-tree.md): its one
        # job, `publish`, asks for the identity token its keyless signature
        # needs, and nothing of the agents' reaches it.
        publisher = _span(text, "publish")
        if publisher is None or "      id-token: write\n" not in text[publisher[0]:publisher[1]]:
            raise FormError("the public release's signing permission must belong to its job `publish`")
        result = "none"
        expected = {**nothing, "id-token": 1}
    elif name in MIRROR:
        # The tick: with the broker, one permission and its steps more.
        pieces = [piece in text for piece in (MIRROR_PERMISSION, MIRROR_STEP, SESSIONS_STEP, HOMES_STEP, TURN_STEP, LEAD_FETCH_STEP, LEAD_REPORT_STEP, PLANE_FETCH_STEP,
                                              PLANE_REPORT_STEP, REOPEN_STEP, LEAD_WRITE_PERMISSION, TRACKER_CREATE_STEP, LEDGERS_FETCH_STEP, LEDGERS_DIRECT_STEP, LEDGER_SOURCES_STEP)]
        if all(pieces):
            result = "broker"
            if _mirror_to_broker(_mirror_to_secrets(text, name), name) != text:
                raise FormError("the broker's pieces of the tick were changed by hand; run scripts/account_source.py --write from a clean file")
            # The trackers' items and the ledgers are fetched side by side by one script (fetch_before_plan.py, 2026-12-24).
            expected = {**nothing, "id-token": 1, "feed_mirror.py": 1, "session_tick.py": 2, "lead_tick.py": 3, "tickets_tick.py": 2,
                        "fetch_before_plan.py": 1, "ledgers_direct.py": 1, "ledger_sources.py": 1, "tick_turn.py": 1}
        elif not any(pieces):
            result = "github-secrets"
            if _mirror_to_secrets(_mirror_to_broker(text, name), name) != text:
                raise FormError("the tick's job was changed by hand where the broker's pieces go")
            expected = nothing
        else:
            raise FormError("the tick has some of the broker's pieces (the permission, the mirror's step, the session store's, the lead's two steps, "
                            "the trackers' three) and not the others")
    elif name in SESSIONS:
        # The session store's run: with the broker, one permission more. Its
        # one step runs in both forms (with github-secrets the job's `if`
        # asks for a broker, so no runner is asked for).
        result = "broker" if SESSIONS_PERMISSION in text else "github-secrets"
        again = (_sessions_to_broker(_sessions_to_secrets(text, name), name) if result == "broker"
                 else _sessions_to_secrets(_sessions_to_broker(text, name), name))
        if again != text:
            raise FormError("the session store's run's permission was changed by hand; run scripts/account_source.py --write from a clean file")
        expected = {**nothing, "id-token": 1 if result == "broker" else 0, "session_tick.py": 1}
    elif name in ONE_GRANT:
        # The heartbeat, and the planner watch: with the broker, one permission more.
        result = "broker" if ONE_GRANT[name][1] in text else "github-secrets"
        again = _wake_to_broker(_wake_to_secrets(text, name), name) if result == "broker" else _wake_to_secrets(_wake_to_broker(text, name), name)
        if again != text:
            raise FormError(f"job `{ONE_GRANT[name][0]}`'s permission was changed by hand; run scripts/account_source.py --write from a clean file")
        expected = {**nothing, "id-token": 1 if result == "broker" else 0}
    elif name in OBSERVE and not specs:
        # A workflow with no model job whose one broker piece is a job's
        # permission (the sandbox caches' publish job): one permission more.
        result = "broker" if OBSERVE_PERMISSIONS[name] in text else "github-secrets"
        again = (_observe_to_broker(_observe_to_secrets(text, name), name) if result == "broker"
                 else _observe_to_secrets(_observe_to_broker(text, name), name))
        if again != text:
            raise FormError(f"job `{OBSERVE[name]}`'s permission was changed by hand; run scripts/account_source.py --write from a clean file")
        expected = {**nothing, "id-token": 1 if result == "broker" else 0}
    elif not specs:
        result = "none"
        expected = nothing
    elif name in OBSERVE and all(tickets) != (OBSERVE_PERMISSIONS[name] in text):
        raise FormError(f"the ticket jobs and job `{OBSERVE[name]}`'s permission are not of the same form")
    elif name in KEEP and all(tickets) != (KEEP_PERMISSION in text):
        raise FormError(f"the ticket jobs and job `{KEEP[name]}`'s permission are not of the same form")
    elif name in READERS and all(tickets) != (READER_PERMISSION in text):
        raise FormError(f"the ticket jobs and job `{READERS[name]}`'s permission are not of the same form")
    elif name in CACHE_LOOKUPS and all(tickets) != (CACHE_LOOKUP_PERMISSION in text):
        raise FormError(f"the ticket jobs and job `{CACHE_LOOKUPS[name]}`'s permission are not of the same form")
    elif name in GATE and all(tickets) != (_span(text, GATE[name][1]) is not None):
        raise FormError(f"the ticket jobs and the gate's ticket job `{GATE[name][1]}` are not of the same form")
    elif all(tickets):
        result = "broker"
        if _to_broker(_to_secrets(text, name), name) != text:
            raise FormError("the broker pieces were changed by hand; run scripts/account_source.py --write from a clean file")
        # A trial's second ticket (TRIAL_TICKET_STEP, TRIAL_EXCHANGE_STEP): one more of each, four more ticket outputs
        # (its slot, its condition, the sealed file's hash in its exchange, and the hash's second source).
        trials = sum(1 for _model, _ticket, purpose in SPECS.get(name, ()) if purpose == TRIAL_PURPOSE)
        # The gate's ticket job: one identity token, one ticket script, one account environment, four ticket outputs (as a model job's:
        # the hash it announces, the condition, the fetch by id and the hash the exchange checks).
        gate = 1 if name in GATE else 0
        expected = {**nothing, "id-token": count + (1 if name in OBSERVE else 0) + (1 if name in KEEP else 0) + len(_readers(name)) + len(_lookups(name)) + gate,
                    "ledgers_fetch.py": len(_readers(name)), "steps.account.outputs.token": count,
                    "account_token.py": count + trials, "account_ticket.py": count + trials + gate, "environment: agent-account-": count + gate,
                    "ACCOUNT_TICKET": count + 2 * trials, ".outputs.ticket": 4 * count + 4 * trials + 4 * gate}
    elif not any(tickets):
        result = "github-secrets"
        if _to_secrets(_to_broker(text, name), name) != text:
            raise FormError("the github-secrets pieces were changed by hand")
        expected = {**nothing, "secrets.CLAUDE_CODE_OAUTH_TOKEN": count, "environment: agent-account-": count, "ledgers_fetch.py": len(_readers(name))}
    else:
        raise FormError("some model jobs have a ticket job and some do not")
    code = _code(text)
    for needle, wanted in expected.items():
        if code.count(needle) != wanted:
            raise FormError(f"`{needle}` appears outside the places scripts/account_source.py writes")
    return result


def to_github_secrets(text: str, name: str) -> str:
    return _to_secrets(text, name) if form(text, name) == "broker" else text


def to_broker(text: str, name: str) -> str:
    return _to_broker(text, name) if form(text, name) == "github-secrets" else text


def convert(text: str, name: str, source: str) -> str:
    return to_broker(text, name) if source == "broker" else to_github_secrets(text, name)


def own_files(root: str) -> set:
    """Every path the business's `.engine-business` lists (scripts/engine.py):
    its own files inside the engine's directories, not the engine's, so the
    engine's tests do not hold them to the engine's rules."""
    path = os.path.join(root, ".engine-business")
    if not os.path.isfile(path):
        return set()
    with open(path, encoding="utf-8") as handle:
        return {line.strip() for line in handle if line.strip() and not line.lstrip().startswith("#") and ".." not in line.strip().split("/")}


def own_workflows(root: str) -> set:
    """The business's own workflow files, which its `.engine-business` lists
    (scripts/engine.py): not the engine's, so not held to its forms."""
    path = os.path.join(root, ".engine-business")
    if not os.path.isfile(path):
        return set()
    with open(path, encoding="utf-8") as handle:
        lines = [line.strip() for line in handle if line.strip() and not line.lstrip().startswith("#")]
    return {line.split("/", 2)[2] for line in lines if line.startswith(".github/workflows/") and line.count("/") == 2}


def workflow_files(root: str) -> list[str]:
    folder = os.path.join(root, ".github", "workflows")
    own = own_workflows(root)
    return [os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.endswith((".yml", ".yaml")) and name not in own]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check or rewrite the workflows for accounts.source in business.yml.")
    parser.add_argument("--write", action="store_true", help="rewrite the workflow files to match business.yml")
    args = parser.parse_args(argv)
    try:
        cfg = config.load()
    except (config.ConfigError, OSError) as error:
        print(f"::error::{error}")
        return 1
    wanted, wrong = cfg.accounts_source, 0
    for path in workflow_files(config.repo_root()):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        name = os.path.basename(path)
        try:
            found = form(text, name)
            changed = convert(text, name, wanted)
        except FormError as error:
            print(f"::error::{name}: {error}")
            wrong += 1
            continue
        if found in ("none", wanted):
            continue
        if args.write:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(changed)
            print(f"{name}: rewritten for accounts.source `{wanted}`.")
        else:
            print(f"::error::{name} is written for accounts.source `{found}`, but business.yml says `{wanted}`. Run scripts/account_source.py --write.")
            wrong += 1
    if not wrong and not args.write:
        print(f"The workflows match accounts.source `{wanted}`.")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
