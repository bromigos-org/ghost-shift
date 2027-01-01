"""scripts/heartbeat.py: one beat of the fleet's own clock. It starts the
tick, sleeps until the next beat is due, and starts heartbeat.yml again.

GitHub is the in-memory one; nothing sleeps (the sleeper is handed in)."""

import contextlib
import io
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

import heartbeat
from agentlib import config, markers
from agentlib.github import ACTIONS_BOT, GitHubError, RateLimited

RUN = 7001   # this beat's own run


class Hub(fx.FakeGitHub):
    """The control repository as the heartbeat sees it: the tick's runs, its
    own run, and the two workflows it starts."""

    def __init__(self):
        super().__init__()
        self.add_repo(fx.CONTROL)
        self.tick_runs = []
        self.listed = []
        self.refusals = {}   # workflow -> errors for its next dispatches, one each (None: let it through)
        self.started(RUN, NOW)

    def started(self, run, when):
        """This run was started (dispatched) at `when`."""
        self.bad_runs[run] = {"id": run, "created_at": markers.iso(when), "run_started_at": markers.iso(when)}

    def workflow_runs(self, owner, name, workflow=None, created=None):
        self._maybe_fail("workflow_runs")
        self.listed.append((owner, name, workflow))
        return list(self.tick_runs) if workflow == "tick.yml" else []

    def repo(self, owner, name):
        self._maybe_fail("repo")
        return super().repo(owner, name)

    def dispatch(self, owner, name, workflow, ref, inputs):
        errors = self.refusals.get(workflow) or []
        error = errors.pop(0) if errors else None
        if error is not None:
            self.log.append(("refused", workflow))
            raise error
        self.log.append(("dispatch", f"{owner}/{name}", workflow, ref, dict(inputs)))


def refused(status=500):
    return GitHubError(status, "POST", "repos/acme/control/actions/workflows/x/dispatches", "@bob ::error::boom")


class Beat(unittest.TestCase):
    def setUp(self):
        self.gh = Hub()
        self.slept = []
        self.clock = NOW

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.clock += timedelta(seconds=seconds)

    def beat(self, cfg="default", carry_on=False, **env):
        """One beat, at NOW (or, with `carry_on`, where the last one ended)."""
        if cfg == "default":
            cfg = fx.cfg()
        if not carry_on:
            self.clock = NOW
        variables = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "GITHUB_REF_NAME": "main", "GITHUB_RUN_ID": str(RUN),
                     "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT, "AGENT_TIMER": "acme-timer",
                     "GITHUB_STEP_SUMMARY": ""}
        variables.update(env)
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), contextlib.redirect_stdout(out):
            try:
                code = heartbeat.beat(self.gh, cfg, sleep=self.sleep, now=lambda: self.clock)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()

    def dispatched(self):
        return [entry[2:] for entry in self.gh.log if entry[0] == "dispatch"]

    TICK = ("tick.yml", "main", {"by": "heartbeat"})
    # The early tick the doorbell asked for says so (docs/sessions.md, "What wakes the system").
    BELL = ("tick.yml", "main", {"by": "bell"})
    NEXT = ("heartbeat.yml", "main", {})

    def test_a_beat_starts_the_tick_sleeps_and_starts_the_next_beat(self):
        code, said = self.beat()
        self.assertEqual(code, 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT], "the tick first, the next beat last, and nothing else")
        self.assertEqual({entry[1] for entry in self.gh.log if entry[0] == "dispatch"}, {"acme/control"}, "in this repository")
        self.assertEqual(self.slept, [600], "ten minutes, the default")
        # In that order: the tick is started before the sleep, the next beat after it.
        self.assertLess(said.index("Started a tick."), said.index("The next beat is due at 20:10:00 UTC"))
        self.assertLess(said.index("sleeping 600 seconds"), said.index("Started the next heartbeat."))
        self.assertNotIn("::warning::", said)
        self.assertNotIn("::error::", said)
        # One cheap look at the tick's runs, and nothing written anywhere.
        self.assertEqual(self.gh.listed, [("acme", "control", "tick.yml")])
        self.assertEqual([entry[0] for entry in self.gh.log], ["dispatch", "dispatch"])

    def test_a_tick_that_is_already_on_its_way_is_not_started_again(self):
        for status in ("queued", "in_progress", "requested", "waiting", "pending"):
            self.gh.log.clear()
            self.gh.tick_runs = [{"id": 31, "status": "completed", "conclusion": "success"}, {"id": 32, "status": status}]
            code, said = self.beat()
            self.assertEqual(code, 0, status)
            self.assertEqual(self.dispatched(), [self.NEXT], f"{status}: no tick, and the chain goes on")
            self.assertIn(f"A tick is already {status.replace('_', ' ')} (run 32): none was started.", said)
            self.assertNotIn("::warning::", said)
        # Ticks that have ended do not count, however they ended.
        self.gh.log.clear()
        self.gh.tick_runs = [{"id": n, "status": "completed", "conclusion": conclusion} for n, conclusion in enumerate(("success", "failure", "cancelled", "skipped"))]
        self.assertEqual(self.beat()[0], 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT])

    def test_the_interval_comes_from_business_yml(self):
        for minutes, seconds in ((2, 120), (5, 300), (10, 600), (30, 1800)):
            self.slept.clear()
            code, said = self.beat(cfg=fx.cfg(tick_minutes=minutes))
            self.assertEqual((code, self.slept), (0, [seconds]), minutes)
            self.assertIn(f"every {minutes} minutes (limits.tick_minutes)", said)
        self.assertEqual(heartbeat.DEFAULT_MINUTES, 10)
        # The longest interval, with every try to start the next beat, fits the job's time limit.
        with open(os.path.join(config.repo_root(), ".github", "workflows", "heartbeat.yml"), encoding="utf-8") as handle:
            limit = int(handle.read().split("timeout-minutes: ")[1].split("\n")[0])
        longest = config.LIMIT_RANGES["tick_minutes"][1] * 60 + sum(heartbeat.RETRY_WAITS)
        self.assertLess(longest + 120, limit * 60)

    def test_the_wait_for_a_runner_comes_off_the_sleep(self):
        """A beat's run is started when the beat before it ends, and then
        waits for a runner. Beats stay one interval apart, not one interval
        plus that wait."""
        for waited, slept in ((0, 600), (45, 555), (240, 360), (539, 61), (540, 60), (600, 60), (7200, 60)):
            self.slept.clear()
            self.gh.started(RUN, NOW - timedelta(seconds=waited))
            self.assertEqual(self.beat()[0], 0)
            self.assertEqual(self.slept, [slept], waited)
        # GitHub does not say when the run was started, or says something odd: the whole interval.
        for odd in (None, {}, {"created_at": "yesterday"}, {"created_at": markers.iso(NOW + timedelta(hours=1))}, {"created_at": None, "run_started_at": 5}):
            self.slept.clear()
            self.gh.bad_runs[RUN] = odd
            self.assertEqual(self.beat()[0], 0)
            self.assertEqual(self.slept, [600], odd)
        self.assertEqual(heartbeat.sleep_seconds(120, 100), 60)
        self.assertEqual(heartbeat.sleep_seconds(120, 10), 110)
        self.assertEqual(heartbeat.sleep_seconds(1800, None), 1800)

    def test_with_the_kill_switch_off_nothing_is_started(self):
        for value in ("false", "", "TRUE", "True", "1", "yes", "off"):
            code, said = self.beat(AGENTS_ENABLED=value)
            self.assertEqual(code, 0, repr(value))
            self.assertIn("the chain ends here", said)
            self.assertNotIn("::error::", said)
        self.assertEqual(self.gh.log, [], "no tick, and no next heartbeat")
        self.assertEqual((self.slept, self.gh.listed, self.gh.calls), ([], [], 0), "it does not even sleep, or ask GitHub anything")

    def test_a_tick_that_cannot_be_started_is_a_warning_and_the_chain_goes_on(self):
        for error in (refused(500), refused(422), refused(403), OSError("down")):
            self.gh.log.clear()
            self.slept.clear()
            self.gh.refusals = {"tick.yml": [error]}
            code, said = self.beat()
            self.assertEqual(code, 0)
            self.assertEqual(self.dispatched(), [self.NEXT], "the next beat is started all the same")
            self.assertEqual(self.slept, [600])
            self.assertEqual(said.count("::warning::"), 1)
            self.assertIn("::warning::the tick was not started", said)
            self.assertIn("The next beat tries again", said)
            self.assertNotIn("::error::", said)
            self.assertNotIn("@bob", said, "what GitHub said cannot mention anyone or be a command")
        # The list of the tick's runs cannot be read: the tick is started anyway.
        self.gh.log.clear()
        self.gh.fail["workflow_runs"] = refused(502)
        code, said = self.beat()
        self.assertEqual(code, 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT])
        self.assertIn("::warning::the tick's runs could not be listed", said)

    def test_a_next_beat_that_cannot_be_started_is_tried_again_and_then_an_error(self):
        # It works on a later try: no error, the chain goes on.
        self.gh.refusals = {"heartbeat.yml": [refused(502), refused(503)]}
        code, said = self.beat()
        self.assertEqual(code, 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT])
        self.assertEqual(self.slept, [600, 15, 30])
        self.assertEqual(said.count("::warning::the next heartbeat was not started"), 2)
        self.assertNotIn("::error::", said)
        # It never works: every try is made, then the run fails and says what to do.
        self.gh.log.clear()
        self.slept.clear()
        self.gh.refusals = {"heartbeat.yml": [refused(500)] * 20}
        code, said = self.beat()
        self.assertEqual(code, 1, "non-zero: the run is red, so the broken chain is seen")
        self.assertEqual(self.dispatched(), [self.TICK])
        self.assertEqual(self.slept, [600, *heartbeat.RETRY_WAITS])
        self.assertEqual([entry for entry in self.gh.log if entry[0] == "refused"], [("refused", "heartbeat.yml")] * (len(heartbeat.RETRY_WAITS) + 1))
        errors = [line for line in said.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(errors), 1)
        for words in ("the next heartbeat could not be started", "THE CHAIN IS BROKEN", "gh workflow run heartbeat.yml", "restarter"):
            self.assertIn(words, errors[0])
        self.assertNotIn("@bob", said)
        self.assertNotIn("Started the next heartbeat", said)

    def test_a_rate_limit_is_waited_out_and_the_chain_goes_on(self):
        """2 Dec 2026: one 403 at 00:26 UTC ended the chain after 165 seconds
        of tries. A rate limit is waited out until GitHub's reset."""
        reset = self.clock.timestamp() + 600 + 40 * 60      # 40 minutes after the beat's sleep
        self.gh.refusals = {"heartbeat.yml": [RateLimited(403, "GET", "repos/acme/control/actions/workflows/tick.yml/runs",
                                                          "API rate limit exceeded for installation", reset)]}
        code, said = self.beat()
        self.assertEqual(code, 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT])
        self.assertEqual(self.slept, [600, 40 * 60 + 5])
        self.assertIn("rate limit", said)
        self.assertNotIn("::error::", said)
        # A 403 that names no reset is asked again every LIMIT_POLL_SECONDS while the job has time.
        self.gh.log.clear()
        self.slept.clear()
        self.gh.refusals = {"heartbeat.yml": [GitHubError(403, "POST", "x", "API rate limit exceeded")] * 3}
        code, _said = self.beat()
        self.assertEqual((code, self.slept), (0, [600] + [heartbeat.LIMIT_POLL_SECONDS] * 3))

    def test_a_rate_limit_past_the_jobs_time_ends_as_before(self):
        reset = self.clock.timestamp() + 3 * 3600
        self.gh.refusals = {"heartbeat.yml": [RateLimited(403, "POST", "x", "API rate limit exceeded", reset)] * 20}
        code, said = self.beat()
        self.assertEqual(code, 1)
        self.assertEqual(self.slept, [600, *heartbeat.RETRY_WAITS], "too far off to wait: the ordinary tries, then the error")
        self.assertIn("THE CHAIN IS BROKEN", said)

    def test_the_job_has_time_to_wait_out_a_limit(self):
        with open(os.path.join(config.repo_root(), ".github", "workflows", "heartbeat.yml"), encoding="utf-8") as handle:
            limit = int(handle.read().split("timeout-minutes: ")[1].split("\n")[0])
        self.assertEqual(limit, heartbeat.JOB_MINUTES)
        self.assertGreaterEqual(limit * 60 - 10 * 60 - heartbeat.JOB_MARGIN_SECONDS, 3600, "with a 10-minute interval a full hour's limit fits")

    def test_it_starts_only_from_the_default_branch(self):
        code, said = self.beat(GITHUB_REF_NAME="feature")
        self.assertEqual(code, 1)
        self.assertIn("::error::", said)
        self.assertIn("not on the default branch `main`", said)
        self.assertEqual((self.gh.log, self.slept), ([], []), "nothing was started: a branch's copy must not become a chain")
        self.assertEqual(self.beat(GITHUB_REF_NAME="")[0], 1)
        self.assertEqual(self.gh.log, [])
        # A default branch of another name is the default branch.
        self.gh.repos[0]["default_branch"] = "trunk"
        self.assertEqual(self.beat(GITHUB_REF_NAME="trunk")[0], 0)
        self.assertEqual(self.dispatched(), [("tick.yml", "trunk", {"by": "heartbeat"}), ("heartbeat.yml", "trunk", {})])
        self.assertEqual(self.beat(GITHUB_REF_NAME="main")[0], 1)
        # GitHub does not say which branch that is: this run's own branch (a
        # link of the chain was started on the default branch by the one before).
        self.gh.log.clear()
        self.gh.fail["repo"] = refused(503)
        code, said = self.beat(GITHUB_REF_NAME="trunk")
        self.assertEqual(code, 0)
        self.assertIn("::warning::the default branch could not be read", said)
        self.assertEqual(self.dispatched(), [("tick.yml", "trunk", {"by": "heartbeat"}), ("heartbeat.yml", "trunk", {})])

    def test_it_runs_on_its_own_pool_never_on_the_agents_runner(self):
        cfg = fx.cfg()
        for timer in (cfg.lane, cfg.public_runner):
            code, said = self.beat(AGENT_TIMER=timer)
            self.assertEqual(code, 1, timer)
            self.assertIn("AGENT_TIMER", said)
            self.assertIn("Nothing was started", said)
        self.assertEqual((self.gh.log, self.slept), ([], []))

    def test_who_may_start_it_and_where(self):
        # The beat before it (a workflow's own token), GitHub's schedule, or an allowed person.
        for env in ({"GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT}, {"GITHUB_ACTOR": fx.OWNER, "GITHUB_TRIGGERING_ACTOR": fx.OWNER},
                    {"GITHUB_EVENT_NAME": "schedule", "GITHUB_ACTOR": "someone", "GITHUB_TRIGGERING_ACTOR": "someone"}):
            self.gh.log.clear()
            self.assertEqual(self.beat(**env)[0], 0, env)
            self.assertEqual(self.dispatched(), [self.TICK, self.NEXT])
        self.gh.log.clear()
        self.slept.clear()
        code, said = self.beat(GITHUB_ACTOR="mallory", GITHUB_TRIGGERING_ACTOR="mallory")
        self.assertEqual(code, 1)
        self.assertIn("may not start this workflow", said)
        code, said = self.beat(GITHUB_REPOSITORY="someone/else")
        self.assertEqual(code, 1)
        self.assertIn("business.yml describes", said)
        self.assertEqual(self.beat(GITHUB_REPOSITORY="")[0], 1)
        self.assertEqual((self.gh.log, self.slept), ([], []))

    def test_the_tick_keepers_restart_by_the_events_app_is_taken(self):
        """2026-12-10: a beat's own dispatch of the next one met five 500s at
        17:02Z and the chain broke. The tick keeper restarts it with the
        business's events App every 15 minutes, and each restart failed here,
        "bromigos-lab-events[bot] may not start this workflow", so no tick ran
        for hours (until then its dispatches were only seen cancelled behind a
        live chain). The App named as `events.app` is taken; no other App is,
        and without `events.app` none is."""
        app = "example-lab-events[bot]"
        named = config.parse(fx.BUSINESS + f'\nevents:\n  app: "{app}"\n')
        code, said = self.beat(cfg=named, GITHUB_ACTOR=app, GITHUB_TRIGGERING_ACTOR=app)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT], "the chain is alive again")
        for cfg, actor, triggering in ((named, "someone-else-app[bot]", "someone-else-app[bot]"), (named, app, "mallory"),
                                       (fx.cfg(), app, app)):
            self.gh.log.clear()
            self.slept.clear()
            code, said = self.beat(cfg=cfg, GITHUB_ACTOR=actor, GITHUB_TRIGGERING_ACTOR=triggering)
            self.assertEqual(code, 1, (actor, triggering))
            self.assertIn("may not start this workflow", said)
            self.assertEqual((self.gh.log, self.slept), ([], []))

    def test_a_business_yml_that_does_not_load_does_not_stop_the_clock(self):
        """The tick itself fails at its first step and says why; when the
        file is mended, ticks are still being started."""
        code, said = self.beat(cfg=None)
        self.assertEqual(code, 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.NEXT])
        self.assertEqual(self.slept, [600])
        out = io.StringIO()
        seen = []

        def broken(**kwargs):
            raise config.ConfigError("`org` is missing")

        with mock.patch.object(heartbeat.config, "load", broken), mock.patch.object(heartbeat, "beat", lambda gh, cfg: seen.append(cfg) or 0), \
                mock.patch.object(heartbeat.runtime, "github_from_env", lambda name: seen.append(name) or self.gh), contextlib.redirect_stdout(out):
            self.assertEqual(heartbeat.main(), 0)
        self.assertEqual(seen, ["CONTROL_TOKEN", None], "the workflow's own token, and no configuration")
        self.assertIn("::warning::business.yml did not load", out.getvalue())
        # It loads business.yml without time zone data: nothing is installed on its machine.
        calls = []
        real = config.load
        with mock.patch.object(heartbeat.config, "load", lambda **kwargs: calls.append(kwargs) or real(**kwargs)), mock.patch.object(heartbeat, "beat", lambda gh, cfg: 0), \
                mock.patch.object(heartbeat.runtime, "github_from_env", lambda name: self.gh), contextlib.redirect_stdout(io.StringIO()):
            heartbeat.main()
        self.assertEqual(calls, [{"need_timezone": False}])

    def test_a_chain_of_beats(self):
        """Each beat's last act starts the next; run in a row they start a
        tick every interval and leave exactly one successor each."""
        for link in range(1, 5):
            self.gh.started(RUN, self.clock - timedelta(seconds=40))   # each waited 40 s for its runner
            self.assertEqual(self.beat(carry_on=True)[0], 0)
            self.assertEqual(self.dispatched(), [self.TICK, self.NEXT] * link)
        self.assertEqual(self.slept, [560] * 4)
        self.assertEqual((self.clock - NOW).total_seconds(), 4 * 560)


class EarlyTick(Beat):
    """The early tick (docs/plane.md): a sleeping beat of a business with
    Plane asks the broker whether Plane rang the bell, and starts the tick
    early when it did; the tick decides everything itself."""

    PLANE = "\ntickets:\n  plane:\n    workspace: acme\n    early_tick: true\n    projects:\n      ACME:\n        default_repo: \"\"\n"
    ENV = {"AGENT_BROKER_URL": "http://broker.example:8080", "AGENT_BROKER_WAKE_URL": "http://broker.example:8087",
           "ACTIONS_ID_TOKEN_REQUEST_URL": "https://runner.example.invalid/idtoken"}

    def run_with(self, answers, cfg=None, **env):
        asked = []
        self.waits = []

        def ask(broker, wait=0):
            asked.append(broker)
            self.waits.append(wait)
            answer = answers.pop(0) if answers else False
            if isinstance(answer, Exception):
                raise answer
            return (answer, ("choice",) if answer else ())

        with mock.patch.object(heartbeat, "ask_wake", ask):
            code, said = self.beat(cfg or config.parse(fx.BUSINESS + self.PLANE, need_timezone=False), **{**self.ENV, **env})
        return code, said, asked

    def test_a_ring_starts_the_tick_early_and_the_beat_keeps_its_time(self):
        code, said, asked = self.run_with([False, True, False])
        self.assertEqual(code, 0)
        self.assertEqual(self.dispatched(), [self.TICK, self.BELL, self.NEXT], "the beat's tick, one early tick (by=bell), the next beat")
        self.assertEqual(sum(self.slept), 600, "the beat is due when it was due")
        self.assertEqual(len(asked), 600 // heartbeat.WAKE_POLL_SECONDS - 1)
        self.assertEqual(set(asked), {("http://broker.example:8080", "http://broker.example:8087")}, "the audience, and the wake port it asks")
        self.assertIn("The bell rang (choice): Started a tick.", said)
        self.assertTrue(all(0 < wait <= heartbeat.WAKE_WAIT_SECONDS for wait in self.waits), self.waits)

    def test_a_waiting_tick_is_not_started_again_and_early_ticks_are_capped(self):
        code, said, asked = self.run_with([True] * 30)
        early = [d for d in self.dispatched() if d in (self.TICK, self.BELL)]
        self.assertEqual(len(early), 1 + heartbeat.MAX_EARLY_TICKS, "the beat's own, and at most five early")
        # A tick waiting to run will see the ring.
        self.gh.log.clear()
        self.gh.tick_runs = [{"id": 9, "status": "queued"}]
        code, said, asked = self.run_with([True])
        self.assertEqual(self.dispatched(), [self.NEXT])
        self.assertIn("The bell rang (choice): A tick is already queued", said)
        # A running one may have read before the ring: one more waits behind it.
        self.gh.log.clear()
        self.gh.tick_runs = [{"id": 9, "status": "in_progress"}]
        code, said, asked = self.run_with([True])
        self.assertEqual(self.dispatched(), [self.BELL, self.NEXT], "the early tick says the bell asked for it")

    def test_a_broker_that_holds_the_question_is_asked_less(self):
        """The broker holds each question until a ring or the wait: a beat
        asks a handful of times, not every thirty seconds."""
        asked = []

        def ask(broker, wait=0):
            asked.append(wait)
            self.sleep(wait)
            return False, ()
        with mock.patch.object(heartbeat, "ask_wake", ask):
            code, said = self.beat(config.parse(fx.BUSINESS + self.PLANE, need_timezone=False), **self.ENV)
        self.assertEqual(code, 0)
        self.assertLessEqual(len(asked), 3, asked)
        self.assertEqual(sum(self.slept), 600, "the beat is due when it was due")

    def test_a_broker_that_cannot_be_asked_is_one_warning_and_the_beat_keeps_asking(self):
        # In the lab, GitHub's identity token endpoint answered 503 once, and the beat stopped asking
        # for its remaining minutes: a ring that came in then waited for the next beat.
        code, said, asked = self.run_with([OSError("refused"), heartbeat.brokerclient.NoToken("503"), True])
        self.assertEqual(code, 0)
        self.assertEqual(len(asked), 600 // heartbeat.WAKE_POLL_SECONDS - 1, "it went on asking")
        self.assertEqual(said.count("::warning::"), 1, "one warning a beat")
        self.assertEqual(sum(self.slept), 600)
        self.assertEqual(self.dispatched(), [self.TICK, self.BELL, self.NEXT], "the ring after the failures still started the tick early")

    def test_the_event_bus_asks_the_bell_without_plane(self):
        cfg = config.parse(fx.BUSINESS + "\nevents:\n  early_tick: true\n", need_timezone=False)
        self.assertTrue(cfg.events_early_tick)
        code, said, asked = self.run_with([True], cfg=cfg)
        self.assertEqual(code, 0)
        self.assertTrue(asked, "the beat waited on the bell")
        self.assertEqual(self.dispatched(), [self.TICK, self.BELL, self.NEXT])
        with mock.patch.object(heartbeat.brokerclient, "post", lambda *a, **k: (200, {"wake": True, "because": ["event", "other"]})), \
                mock.patch.object(heartbeat.brokerclient, "identity_token", lambda _aud: "token"):
            self.assertEqual(heartbeat.ask_wake(("http://broker.example:8080", "http://broker.example:8087")), (True, ("event",)))

    def test_without_plane_or_the_broker_it_only_sleeps(self):
        for cfg, env in ((fx.cfg(), {}), (config.parse(fx.BUSINESS + self.PLANE.replace("    early_tick: true\n", ""), need_timezone=False), {}),
                         (None, {"AGENT_BROKER_URL": ""}), (None, {"AGENT_BROKER_URL": "ftp://x"}), (None, {"AGENT_BROKER_WAKE_URL": ""})):
            self.gh.log.clear()
            code, said, asked = self.run_with([True], cfg=cfg, **env)
            self.assertEqual((asked, self.slept[-1:]), ([], [600]), env)


if __name__ == "__main__":
    unittest.main()
