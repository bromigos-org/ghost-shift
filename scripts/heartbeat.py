#!/usr/bin/env python3
"""The fleet's own clock: heartbeat.yml's one step.

GitHub's `schedule` trigger starts runs late or not at all (for this
account: hours late, for a schedule of minutes). So the tick is not left to
it. One run of this script is one beat:

  1. start the tick now (`tick.yml`, on this branch, which must be the
     default branch), unless a tick is already queued or running;
  2. sleep until the next beat is due (`limits.tick_minutes` in
     business.yml, 10 by default);
  3. start heartbeat.yml again, and end.

The run started in step 3 waits in heartbeat.yml's concurrency group until
this run has ended, and then is the next beat. That is the whole chain:
exactly one run at a time, each starting its successor as its last act.
heartbeat.yml's header says what happens when a second run turns up (the
hourly restarter, or a person): it becomes the next link, never a second
chain.

How the chain ends. The kill switch is the job's `if:` in heartbeat.yml:
with AGENTS_ENABLED anything but `true`, the next run's job is skipped, it
starts no successor, and the chain is over. This script cannot look the
switch up itself while it runs: a workflow's own token has no permission
for repository variables, whatever `actions:` says (GitHub has no such
scope for it). So a switch that goes off during the sleep costs one more
run that is started and skipped at once, on no runner; the tick started
by a beat is stopped by its own `if:` the same way. Starting the chain
again is `gh workflow run heartbeat.yml`, or the restarter's next run.

What goes wrong, and what then:
  * the tick cannot be started (GitHub said no): a warning, and the beat
    goes on. The next beat tries again;
  * the list of tick runs cannot be read: the tick is started anyway (its
    own concurrency group keeps ticks from overlapping);
  * the next heartbeat cannot be started, after several tries: an error,
    and this run fails. The chain is broken until the restarter's schedule
    or a person starts it again; the message says so;
  * business.yml does not load: a warning, the default interval, and the
    chain goes on (the tick itself fails at its first step and says why).

The early tick (docs/plane.md, "The early tick"). While it sleeps, a beat
of a business with `tickets.plane.early_tick: true` waits on the account
broker's bell (`POST /v1/wake {"wait": n}` on the broker's wake port, with
this job's identity token, which the broker takes from heartbeat.yml on the
default branch only): the broker holds the question until something rings
it (a verified Plane event, the lead's start request, a person's choice on
a card in the session store) or up to WAKE_WAIT_SECONDS. When it rang, the
beat starts the tick now, unless one is already waiting to run (a running
one may have read too early, so one is started to wait behind it), at most
MAX_EARLY_TICKS times a beat; the broker hands the bell out at most once
every two minutes however many events arrive. A broker from before the
wait answers at once, and the beat then asks every WAKE_POLL_SECONDS, as
before. The tick re-reads everything and decides, as on any tick: a ring
never starts work. A broker that cannot be asked is one warning a beat,
and the beat keeps asking (a passing failure costs one ask, not the rest of
the beat).

It holds this workflow's own token and nothing else: `actions: write` (to
start the two workflows and list the tick's runs) and `contents: read` (the
checkout), and an identity token it shows the broker for that one bit. No
App key, no secret, no environment. It reads nothing but
business.yml and GitHub's answers about this repository's runs, and it
passes no text from anywhere into what it starts: the tick gets the one
fixed input `by=heartbeat`, the next heartbeat none.

Reads: CONTROL_TOKEN (the workflow's own token), AGENTS_ENABLED and
AGENT_TIMER (repository variables, through the job's environment), and the
runner's GITHUB_REPOSITORY, GITHUB_REF_NAME, GITHUB_RUN_ID.

Standard library only, and no time zone data.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, markers, prompts, runtime, starts  # noqa: E402
from agentlib.github import GitHubError, RateLimited  # noqa: E402

TICK = "tick.yml"
HEARTBEAT = "heartbeat.yml"
# What the tick is told about who started it (tick.yml's one input). The
# status feed's `driver` is made from it.
BY = "heartbeat"
# The tick's `by`: a beat, or the tracker's doorbell between beats.
BYS = ("heartbeat", "bell")
DEFAULT_MINUTES = config.LIMIT_DEFAULTS["tick_minutes"]
# A beat never sleeps less than this, however late its run started.
MIN_SLEEP_SECONDS = 60
# A tick run in one of these states is on its way: no second one is started.
ON_ITS_WAY = ("queued", "in_progress", "requested", "waiting", "pending")
# Starting the next heartbeat is tried this many more times, this far apart.
# All of it, with the longest interval, stays inside the job's time limit.
RETRY_WAITS = (15, 30, 60, 60)
# A rate limit is waited out, not counted as a try: GitHub says when it may be
# asked again (at most an hour), and the beat waits until then, while its job
# has time left (heartbeat.yml `timeout-minutes`, JOB_MINUTES), keeping
# JOB_MARGIN_SECONDS for the last try and the run's own end. On 2 Dec 2026 one
# 403 at 00:26 UTC ended the chain after 165 seconds of tries; no beat started
# a tick until a person did at 03:32.
JOB_MINUTES = 75
JOB_MARGIN_SECONDS = 120
LIMIT_POLL_SECONDS = 120          # a limit with no reset named: asked again this often
# The early tick: how long the broker may hold a question until the bell
# rings (a broker from before that answers at once, and then the beat asks
# at most every WAKE_POLL_SECONDS), and how many ticks a beat starts early
# at most (the broker hands the bell out at most once every two minutes).
WAKE_WAIT_SECONDS = 240
WAKE_POLL_SECONDS = 30
MAX_EARLY_TICKS = 5
# A tick run in one of these states has not started reading: it will see
# what rang the bell, and no early tick is started.
WAITING = ("queued", "requested", "waiting", "pending")


def warn(message: str) -> None:
    print(f"::warning::{prompts.one_line(message, 400)}", flush=True)


def said(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def interval_seconds(cfg) -> int:
    """How far apart two beats are."""
    minutes = cfg.limit("tick_minutes") if cfg is not None else DEFAULT_MINUTES
    return int(minutes) * 60


def sleep_seconds(interval: int, waited: float | None) -> int:
    """How long this beat sleeps. Its run was started when the beat before
    it ended and then waited for a runner; that wait comes off, so that
    beats stay one interval apart instead of drifting by a runner's start
    each time. Never less than a minute, never more than the interval."""
    if waited is None or waited <= 0:
        return interval
    return int(max(min(MIN_SLEEP_SECONDS, interval), min(interval, interval - waited)))


def waited_for_a_runner(gh, owner: str, repo: str, run_id: int, now: datetime) -> float | None:
    """Seconds between this run being started and now, or None if GitHub
    does not say."""
    try:
        run = gh.workflow_run(owner, repo, run_id) if run_id else None
        stamp = (run or {}).get("run_started_at") or (run or {}).get("created_at")
        return (now - markers.parse_time(stamp)).total_seconds() if stamp else None
    except (GitHubError, ValueError, TypeError, AttributeError):
        return None


def tick_on_its_way(gh, owner: str, repo: str, states: tuple = ON_ITS_WAY) -> dict | None:
    """A tick run in one of `states` (queued or running), if there is one."""
    for run in gh.workflow_runs(owner, repo, TICK):
        if run.get("status") in states and starts.a_tick(run):
            return run
    return None


def start_tick(gh, owner: str, repo: str, ref: str, states: tuple = ON_ITS_WAY, by: str = "heartbeat") -> str:
    """Step 1 (and an early tick, with `states` WAITING and `by` `bell`: the
    tracker's doorbell asked for it; docs/sessions.md, "What wakes the
    system"). Returns what was done, in words. Never raises."""
    try:
        running = tick_on_its_way(gh, owner, repo, states)
    except Exception as error:  # noqa: BLE001
        warn(f"the tick's runs could not be listed ({said(error)}); starting a tick anyway")
        running = None
    if running is not None:
        return f"A tick is already {str(running.get('status')).replace('_', ' ')} (run {running.get('id')}): none was started."
    try:
        gh.dispatch(owner, repo, TICK, ref, {"by": by if by in BYS else BY})
    except Exception as error:  # noqa: BLE001
        warn(f"the tick was not started ({said(error)}). The next beat tries again")
        return "The tick was not started."
    return "Started a tick."


def limit_reset(error: Exception) -> float | None:
    """When a refusal was GitHub's rate limit: the Unix time GitHub said it
    may be asked again, or 0.0 when it named none. None for any other
    refusal."""
    if isinstance(error, RateLimited):
        return float(error.reset or 0.0)
    status, text = getattr(error, "status", None), str(error).lower()
    if status == 429 or (status == 403 and "rate limit" in text):
        return 0.0
    return None


def start_next(gh, owner: str, repo: str, ref: str, sleep, now=None, deadline: float | None = None) -> Exception | None:
    """Step 3. None when the next heartbeat was started; else the last error.
    A rate limit is waited out until GitHub's reset, while `deadline` (a
    Unix time) allows; any other refusal is tried again RETRY_WAITS apart."""
    waits = list(RETRY_WAITS)
    start = now().timestamp() if now is not None else 0.0
    waited = 0.0
    while True:
        try:
            gh.dispatch(owner, repo, HEARTBEAT, ref, {})
            return None
        except Exception as error:  # noqa: BLE001
            reset = limit_reset(error)
            if reset is not None and now is not None and deadline is not None:
                # The clock as the waits so far moved it (a test's clock stands still).
                at = max(now().timestamp(), start + waited)
                wait = max(MIN_SLEEP_SECONDS, int(reset - at) + 5) if reset else LIMIT_POLL_SECONDS
                if at + wait <= deadline:
                    warn(f"the next heartbeat was not started: GitHub's rate limit ({said(error)}). Waiting {wait} seconds, until it may be "
                         "asked again; the chain is kept")
                    sleep(wait)
                    waited += wait
                    continue
            if not waits:
                return error
            warn(f"the next heartbeat was not started ({said(error)}). Trying again")
            pause = waits.pop(0)
            sleep(pause)
            waited += pause


def wake_broker(cfg) -> tuple:
    """(the broker, its wake port's address) to ask for the early tick, or
    ('', ''): a business with Plane and `tickets.plane.early_tick: true`, or
    with `events.early_tick: true` (the event bus, docs/events.md),
    the broker as its accounts' source, its address in AGENT_BROKER_URL
    (the identity token's audience) and its wake port's in
    AGENT_BROKER_WAKE_URL (the one port of the broker the heartbeat's pod
    may reach)."""
    if cfg is None or not ((cfg.plane is not None and cfg.plane.early_tick) or cfg.events_early_tick) or cfg.accounts_source != "broker":
        return "", ""
    broker, wake = runtime.env("AGENT_BROKER_URL").rstrip("/"), runtime.env("AGENT_BROKER_WAKE_URL").rstrip("/")
    if not broker or not wake or not brokerclient.BROKER_URL_RE.fullmatch(broker) or not brokerclient.BROKER_URL_RE.fullmatch(wake):
        return "", ""
    return broker, wake


def ask_wake(where: tuple, wait: int = 0) -> tuple:
    """(rang, why): did something ring the bell (Plane, the lead's start
    request, a person's choice on a card, VECTOR's desk, an event on the
    bus: docs/events.md)? The broker holds the question up
    to `wait` seconds for a ring. `where`: (the broker's address, the
    identity token's audience; its wake port's). Raises OSError,
    brokerclient.NoToken or ValueError when the broker could not be asked."""
    broker, wake = where
    status, data = brokerclient.post(wake, "/v1/wake", lambda: brokerclient.identity_token(broker), {"wait": int(wait)} if wait else {},
                                     sleep=lambda _seconds: None, timeout=wait + 15)
    if status != 200:
        raise ValueError(f"the account broker answered {status}")
    because = data.get("because") if isinstance(data.get("because"), list) else []
    return data.get("wake") is True, tuple(word for word in because if word in ("plane", "lead", "choice", "desk", "event"))


def start_early(gh, owner: str, repo: str, ref: str) -> str:
    """An early tick, for a ring. Unlike the beat's own, a tick that is
    running does not stop it: it may have read before the ring, so one is
    started to wait behind it. A tick already waiting to run will see the
    ring. Never raises."""
    return start_tick(gh, owner, repo, ref, WAITING, by="bell")


def listen(gh, owner: str, repo: str, ref: str, seconds: int, broker: tuple, sleep, now) -> int:
    """Sleep `seconds`, waiting on the broker's bell meanwhile (only with
    `broker`): each question is held by the broker until a ring or up to
    WAKE_WAIT_SECONDS, and an answer that comes back sooner without one is
    paced to WAKE_POLL_SECONDS. Returns how many ticks were started early."""
    due = now().timestamp() + seconds
    early, warned = 0, False
    while broker and broker[1]:
        left = due - now().timestamp()
        if left <= WAKE_POLL_SECONDS:
            break
        asked = now().timestamp()
        try:
            woken, because = ask_wake(broker, int(min(WAKE_WAIT_SECONDS, left - WAKE_POLL_SECONDS)))
        except (OSError, ValueError, brokerclient.NoToken) as error:
            # One warning a beat, and the beat keeps asking: a passing failure (GitHub's identity
            # token endpoint answering 503 once) must not cost the rest of the beat its early tick.
            if not warned:
                warn(f"the account broker could not be asked for the early tick ({said(error)}); this beat asks again every {WAKE_POLL_SECONDS} seconds")
                warned = True
            woken, because = False, ()
        if woken and early < MAX_EARLY_TICKS:
            early += 1
            print(f"The bell rang ({', '.join(because) or 'Plane'}): {start_early(gh, owner, repo, ref)}", flush=True)
        took = now().timestamp() - asked
        if took < WAKE_POLL_SECONDS:
            sleep(int(WAKE_POLL_SECONDS - took))
    left = due - now().timestamp()
    if left > 0:
        sleep(int(left))
    return early


def beat(gh, cfg, sleep=time.sleep, now=None) -> int:
    """One beat. 0, or 1 when the chain could not be carried on (or must
    not be started from here)."""
    now = now or (lambda: datetime.now(timezone.utc))
    if runtime.env("AGENTS_ENABLED") != "true":
        # The job's `if:` does not let a run get here. If one does, the
        # chain ends here, as the switch means.
        print("AGENTS_ENABLED is not `true`: the agents are switched off. No tick, and no next heartbeat: the chain ends here.")
        return 0
    here = runtime.env("GITHUB_REPOSITORY")
    if "/" not in here:
        runtime.fail("GITHUB_REPOSITORY is not set: this step runs only inside a workflow job.")
    owner, repo = here.split("/", 1)
    ref = runtime.env("GITHUB_REF_NAME")
    if cfg is not None:
        runtime.require_control_repo(cfg)
        # The tick keeper (broker/tickkeeper.py) restarts a broken chain with the business's events App. Until
        # 2026-12-10 this refused it: its dispatches were only ever seen cancelled behind a live chain, and when a
        # beat's own dispatch met five 500s at 17:02Z the keeper's every restart failed here, and no tick ran for hours.
        if not runtime.events_app_dispatch(cfg):
            runtime.require_actor(cfg)
        timer = runtime.env("AGENT_TIMER")
        if timer and timer in (cfg.lane, cfg.public_runner, f"{cfg.lane}-amd64"):
            # A lane's machine reaches the model gateway and the account
            # broker, and a beat would hold it for the whole interval.
            runtime.fail(f"repository variable AGENT_TIMER is `{timer}`, which is the runner the agents' jobs use. The heartbeat has a pool of "
                         "its own, which reaches GitHub and nothing else (docs/setup.md). Nothing was started.")
    try:
        default = gh.repo(owner, repo).get("default_branch")
    except Exception as error:  # noqa: BLE001
        warn(f"the default branch could not be read ({said(error)}); going on with this run's own branch, `{ref}`")
        default = ref
    if not ref or ref != default:
        # A chain started from another branch would run that branch's copy
        # of this script, for ever, with this repository's token.
        runtime.fail(f"this run is on `{ref or '(unknown)'}`, not on the default branch `{default}`. The heartbeat starts only from the default branch. "
                     "Nothing was started.")

    interval = interval_seconds(cfg)
    deadline = now().timestamp() + JOB_MINUTES * 60 - JOB_MARGIN_SECONDS
    waited = waited_for_a_runner(gh, owner, repo, runtime.run_id(), now())
    print(start_tick(gh, owner, repo, ref), flush=True)
    seconds = sleep_seconds(interval, waited)
    due = now().timestamp() + seconds
    broker = wake_broker(cfg) if cfg is not None else ("", "")
    print(f"The next beat is due at {time.strftime('%H:%M:%S UTC', time.gmtime(due))}: every {interval // 60} minutes (limits.tick_minutes), "
          f"sleeping {seconds} seconds" + (", and starting the tick early when Plane rings the bell." if broker[1] else "."), flush=True)
    if broker[1]:
        listen(gh, owner, repo, ref, seconds, broker, sleep, now)
    else:
        sleep(seconds)
    error = start_next(gh, owner, repo, ref, sleep, now, deadline)
    if error is not None:
        broken = (f"the next heartbeat could not be started ({said(error)}). THE CHAIN IS BROKEN: no tick is started until a heartbeat is started again. "
                  "The restarter does that (this workflow's own schedule, about hourly, when GitHub runs it); to do it now: gh workflow run heartbeat.yml")
        print(f"::error::{prompts.one_line(broken, 600)}")
        runtime.summary("### Heartbeat\n\nThe next heartbeat could not be started. The chain is broken until the restarter's schedule or a person starts it again: "
                        "`gh workflow run heartbeat.yml`.\n")
        return 1
    print("Started the next heartbeat. It waits until this run has ended.")
    return 0


def main() -> int:
    try:
        # Without the time zone check: nothing here needs it, and nothing is
        # installed on this job's machine.
        cfg = config.load(need_timezone=False)
    except (config.ConfigError, OSError) as error:
        warn(f"business.yml did not load ({error}); beating every {DEFAULT_MINUTES} minutes until it does")
        cfg = None
    return beat(runtime.github_from_env("CONTROL_TOKEN"), cfg)


if __name__ == "__main__":
    sys.exit(main())
