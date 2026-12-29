"""GitHub's rate limit (agentlib/github.py `limit_wait`, `RateLimited`;
scripts/plan.py, act.py and work.py; docs/how-it-works.md, "GitHub's rate
limit").

A request GitHub refused for the installation's limit waits for the reset
its headers name, within what the step may wait; past that, the step stops
where it is safe to: the Plan anywhere (it writes nothing, and no plan is
written), Act only between two actions, a work run's publish after waiting
up to seventy minutes, its start taken back if it still cannot. The headers
here are GitHub's own shapes ("Rate limits for the REST API", read
2026-12-02).
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub

import act as act_script
import plan as plan_script
import status as status_script
import work as work_script
from agentlib import forgestarts, github, plancost
from agentlib.github import GitHub, GitHubError, RateLimited

NOW = 1796145600.0      # 2026-12-01 17:20 UTC


class Headers(dict):
    def get(self, name, default=None):
        return next((v for k, v in self.items() if k.lower() == name.lower()), default)


def primary(reset_in=600, status=403):
    """The primary limit, as GitHub answers it for an App installation."""
    return (status, Headers({"x-ratelimit-limit": "5650", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW + reset_in)),
                             "x-ratelimit-used": "5650", "x-ratelimit-resource": "core"}),
            b'{"message":"API rate limit exceeded for installation ID 186676323.","documentation_url":"https://docs.github.com/rest/overview/rate-limits-for-the-rest-api"}')


def secondary(after=60, status=403):
    return (status, Headers({"retry-after": str(after), "x-ratelimit-limit": "5650", "x-ratelimit-remaining": "4000"}),
            b'{"message":"You have exceeded a secondary rate limit. Please wait a few minutes before you try again."}')


OK = (200, Headers({"x-ratelimit-remaining": "4999", "x-ratelimit-limit": "5650", "x-ratelimit-reset": str(int(NOW + 3600))}), b'{"ok": true}')


class Clock:
    def __init__(self):
        self.now = NOW
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def client(answers, limit_wait=0.0, token="no-token"):
    clock = Clock()
    gh = GitHub(token, limit_wait=limit_wait, sleep=clock.sleep, clock=clock)
    queue = list(answers)
    sent = []

    class Answer(io.BytesIO):
        def __init__(self, status, headers, body):
            super().__init__(body)
            self.status, self.headers = status, headers

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout=None):
            sent.append((request.get_method(), request.full_url))
            status, headers, body = queue.pop(0)
            if status >= 400:
                raise urllib.error.HTTPError(request.full_url, status, "refused", headers, io.BytesIO(body))
            return Answer(status, headers, body)
    patcher = mock.patch("urllib.request.build_opener", lambda *a: Opener())
    return gh, clock, sent, patcher


class Refusals(unittest.TestCase):
    def test_what_is_a_refusal_for_the_limit(self):
        self.assertEqual(github.limit_wait(*primary(600)[:2], NOW), 601)
        self.assertEqual(github.limit_wait(*primary(600, status=429)[:2], NOW), 601)
        self.assertEqual(github.limit_wait(*secondary(60)[:2], NOW), 60)
        self.assertEqual(github.limit_wait(*secondary(30, status=429)[:2], NOW), 30)
        self.assertEqual(github.limit_wait(403, Headers({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW - 5))}), NOW), 1.0)
        # Not the limit: another 403 (no permission), a 404, a 403 that says
        # allowance is left, a 500.
        for status, headers in ((403, Headers({"x-ratelimit-remaining": "12", "x-ratelimit-reset": str(int(NOW + 60))})), (404, primary()[1]),
                                (403, Headers({})), (500, secondary()[1])):
            self.assertIsNone(github.limit_wait(status, headers, NOW), (status, dict(headers)))


class UnsaidLimit(unittest.TestCase):
    def test_a_refusal_that_only_says_rate_limit_is_the_limit(self):
        """No headers that say when it ends: still the limit, for a minute,
        so Act stops between actions instead of failing."""
        words = (403, Headers({}), b'{"message":"API rate limit exceeded for installation ID 186676323."}')
        gh, clock, sent, patcher = client([words])
        with patcher, self.assertRaises(RateLimited) as caught:
            gh.get("repos/acme/app/issues/7")
        self.assertEqual(caught.exception.reset, NOW + github.UNSAID_LIMIT_SECONDS)
        self.assertIs(gh.exhausted, caught.exception)

    def test_another_403_is_not_the_limit(self):
        gh, clock, sent, patcher = client([(403, Headers({}), b'{"message":"Resource not accessible by integration"}')])
        with patcher, self.assertRaises(GitHubError) as caught:
            gh.get("repos/acme/app/issues/7")
        self.assertNotIsInstance(caught.exception, RateLimited)
        self.assertIsNone(gh.exhausted)


class Waiting(unittest.TestCase):
    def test_it_waits_for_the_reset_then_asks_again(self):
        gh, clock, sent, patcher = client([primary(600), OK], limit_wait=70 * 60)
        with patcher, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(gh.get("repos/acme/app/issues/7"), {"ok": True})
        self.assertEqual(clock.slept, [601])
        self.assertEqual(len(sent), 2)
        self.assertEqual(gh.limit_waited, 601)
        self.assertEqual(gh.waited_words(), "waited 10 minutes for GitHub's allowance")
        self.assertIn("GitHub's rate limit: waiting 10.0 min for its allowance (GET issues/N)", out.getvalue())

    def test_a_refused_write_is_asked_again_too(self):
        gh, clock, sent, patcher = client([secondary(60), OK], limit_wait=300)
        with patcher, contextlib.redirect_stdout(io.StringIO()):
            gh.request("POST", "repos/acme/app/pulls", body={"title": "x"})
        self.assertEqual([m for m, _u in sent], ["POST", "POST"])
        self.assertEqual(clock.slept, [60])

    def test_past_the_wait_it_stops_and_asks_nothing_more_until_the_reset(self):
        gh, clock, sent, patcher = client([primary(600)], limit_wait=10)
        with patcher:
            with self.assertRaises(RateLimited) as caught:
                gh.get("repos/acme/app/issues/7")
            self.assertIsInstance(caught.exception, GitHubError)
            self.assertEqual((caught.exception.status, caught.exception.reset), (403, NOW + 601))
            self.assertEqual(clock.slept, [])
            # Every request after it is refused at once, unsent.
            with self.assertRaises(RateLimited):
                gh.get("repos/acme/app/issues/8")
        self.assertEqual(len(sent), 1)
        self.assertIs(gh.exhausted, caught.exception)
        # After the reset it asks again.
        gh2, clock2, sent2, patcher2 = client([primary(600), OK], limit_wait=0)
        with patcher2:
            with self.assertRaises(RateLimited):
                gh2.get("repos/acme/app/issues/7")
            clock2.now += 700
            self.assertEqual(gh2.get("repos/acme/app/issues/7"), {"ok": True})
        self.assertIsNone(gh2.exhausted)

    def test_the_default_never_waits(self):
        gh, clock, sent, patcher = client([secondary(1)])
        with patcher, self.assertRaises(RateLimited):
            gh.get("repos/acme/app")
        self.assertEqual(clock.slept, [])

    def test_an_installation_token_never_waits_past_its_life(self):
        gh, clock, sent, patcher = client([primary(56 * 60)], limit_wait=70 * 60, token="ghs_" + "x" * 36)
        with patcher, self.assertRaises(RateLimited):
            gh.get("repos/acme/app")
        self.assertEqual(clock.slept, [])
        gh, clock, sent, patcher = client([primary(50 * 60), OK], limit_wait=70 * 60, token="ghs_" + "x" * 36)
        with patcher, contextlib.redirect_stdout(io.StringIO()):
            gh.get("repos/acme/app")
        self.assertEqual(clock.slept, [50 * 60 + 1])

    def test_other_errors_are_as_before(self):
        gh, clock, sent, patcher = client([(404, Headers({}), b'{"message":"Not Found"}')], limit_wait=600)
        with patcher, self.assertRaises(GitHubError) as caught:
            gh.get("repos/acme/app")
        self.assertNotIsInstance(caught.exception, RateLimited)
        self.assertIsNone(gh.exhausted)


def refused(path="repos/acme/app/issues"):
    return RateLimited(403, "GET", path, "API rate limit exceeded for installation ID 1.", NOW + 600)


class PlanStep(unittest.TestCase):
    """The tick's Plan: a few seconds of waiting at most; past that no plan,
    Act does not run, and the step ends cleanly."""

    def run_plan(self, build_plan):
        from test_plan_cost import busy_org
        out = io.StringIO()
        gh = busy_org()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": "77", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                             "GITHUB_OUTPUT": os.path.join(folder, "output")}), \
                mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh), \
                mock.patch.object(plan_script.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_script.schedules, "load_all", lambda path: []), \
                mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None), \
                mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), \
                mock.patch.object(plan_script, "shipped_due", lambda cfg, now: False), \
                mock.patch.object(plan_script.planner, "build_plan", lambda *a, **k: build_plan(gh, *a, **k)):
            code = plan_script.main(["--out", os.path.join(folder, "plan.json")])
            written = os.path.exists(os.path.join(folder, "plan.json"))
            with open(os.path.join(folder, plan_script.COST_FILE), encoding="utf-8") as handle:
                cost = json.load(handle)
            try:
                with open(os.path.join(folder, "output"), encoding="utf-8") as handle:
                    outputs = handle.read()
            except FileNotFoundError:
                outputs = ""
        return code, out.getvalue(), written, cost, outputs

    def test_a_refusal_the_planner_raised_ends_the_tick_cleanly(self):
        def fails(gh, *args, clock=None, **kwargs):
            with clock.phase("load_ledgers"):
                raise refused("repos/acme/control/issues")
        code, said, written, cost, outputs = self.run_plan(fails)
        self.assertEqual((code, written, cost["outcome"]), (0, False, "no_allowance"))
        self.assertIn("::notice::No GitHub allowance left for this tick (403 on GET issues)", said)
        self.assertEqual(outputs.splitlines(), ["write_repos=", "actions=0"])
        self.assertIn("Plan cost (no_allowance", said)
        self.assertTrue(plancost.ledger_line(cost).startswith("<!-- agent-plan-cost run=77 "))

    def test_a_refusal_the_planner_swallowed_still_leaves_no_plan(self):
        """The planner turns a failed read into a warning and goes on; a plan
        made on half a read is never acted on."""
        def swallows(gh, *args, clock=None, **kwargs):
            plan = {"actions": [{"type": "work"}], "warnings": [], "write_repos": ["app"], "groom_report": []}
            gh.exhausted = refused()
            return plan
        code, said, written, cost, outputs = self.run_plan(swallows)
        self.assertEqual((code, written, cost["outcome"]), (0, False, "no_allowance"))
        self.assertEqual(outputs.splitlines(), ["write_repos=", "actions=0"])

    def test_any_other_failure_is_a_failure_as_before(self):
        def fails(gh, *args, clock=None, **kwargs):
            raise GitHubError(502, "GET", "repos/acme/control/issues", "bad gateway")
        code, said, written, cost, outputs = self.run_plan(fails)
        self.assertEqual((code, cost["outcome"]), (1, "failed"))


class Act(unittest.TestCase):
    """Act stops between actions, never inside one."""

    def test_after_the_allowance_runs_out_no_action_is_begun(self):
        actor = act_script.Actor.__new__(act_script.Actor)
        actor.cfg = fx.cfg()
        actor.place, actor.forge_silent = forgestarts.Place(actor.cfg), False
        actor.write, actor.control, actor.results, actor.failed = FakeGitHub(), FakeGitHub(), [], False
        done = []

        def record(what, where, outcome, ok=True):
            actor.results.append((what, where, outcome))

        def stuck(a):
            done.append(a["number"])
            if a["number"] == 2:
                actor.write.exhausted = refused()
                raise actor.write.exhausted
        actor.record, actor.stuck = record, stuck
        actor.run({"actions": [{"type": "stuck", "repo": "app", "number": n} for n in (1, 2, 3, 4)]})
        self.assertEqual(done, [1, 2])
        self.assertEqual([r[0] for r in actor.results], ["not done", "not done", "not done"])
        self.assertIn("GitHub's allowance ran out in it", actor.results[0][2])
        self.assertIn("no GitHub allowance left this tick; the next tick plans it again", actor.results[-1][2])

    def test_a_plan_that_starts_runs_waits_for_the_tokens_reset_when_it_is_near(self):
        """2026-12-14 19:56Z: 18 selected, this workflow's own token at 0
        with its reset at 19:59; Act waited 10 seconds, left all 18 undone,
        and no work run was created from 18:27 to past 20:00."""
        self.assertEqual(act_script.control_wait({"actions": [{"type": "work", "repo": "app", "issue": 7}]}), 6 * 60)
        self.assertEqual(act_script.control_wait({"actions": [{"type": "schedule", "id": "x"}, {"type": "label"}]}), 6 * 60)
        self.assertEqual(act_script.control_wait({"actions": [{"type": "clear_working", "repo": "app", "number": 1}]}), act_script.ACT_LIMIT_WAIT)
        self.assertEqual(act_script.control_wait({}), act_script.ACT_LIMIT_WAIT)
        # The client then waits the three minutes to the reset and dispatches.
        gh, clock, _sent, patcher = client([primary(180), OK], limit_wait=act_script.control_wait({"actions": [{"type": "work"}]}))
        with patcher, contextlib.redirect_stdout(io.StringIO()):
            gh.get("repos/acme/agents")
        self.assertEqual([round(s) for s in clock.slept], [181], "it waited for the reset and went on")
        gh, _clock, _sent, patcher = client([primary(180)], limit_wait=act_script.ACT_LIMIT_WAIT)
        with patcher, self.assertRaises(RateLimited):
            gh.get("repos/acme/agents")

    def actor(self):
        actor = act_script.Actor.__new__(act_script.Actor)
        actor.cfg = fx.cfg()
        actor.place, actor.forge_silent = forgestarts.Place(actor.cfg), False
        actor.write, actor.control, actor.results, actor.failed = FakeGitHub(), FakeGitHub(), [], 0
        return actor

    def test_a_spent_allowance_is_not_a_failed_round(self):
        """2026-12-12, tick 49040046684: "clear_working failed: control#2794:
        403 API rate limit exceeded for installation" failed Act, exit 1."""
        actor, done = self.actor(), []

        def clear_working(a):
            done.append(a["number"])
            if a["number"] == 2:
                actor.write.exhausted = refused()
                raise actor.write.exhausted
        actor.clear_working = clear_working
        with contextlib.redirect_stdout(io.StringIO()) as out:
            actor.run({"actions": [{"type": "clear_working", "repo": "agents", "number": n} for n in (1, 2, 3)]})
        self.assertEqual((done, actor.failed), ([1, 2], 0))
        self.assertEqual([r[0] for r in actor.results], ["not done", "not done"])
        self.assertIn("GitHub's allowance ran out during Act (403 ", out.getvalue())
        self.assertIn("2 actions left undone for the next tick to plan again; not a failed round.", out.getvalue())

    def test_a_handler_that_caught_the_refusal_itself_does_not_fail_the_round(self):
        actor = self.actor()

        def stuck(a):
            actor.write.exhausted = refused()
            actor.record("stuck failed", "app#1", "403 API rate limit exceeded for installation", ok=False)
        actor.stuck = stuck
        with contextlib.redirect_stdout(io.StringIO()):
            actor.run({"actions": [{"type": "stuck", "repo": "app", "number": 1}]})
        self.assertEqual(actor.failed, 0)

    def test_any_other_failure_still_fails_the_round(self):
        actor = self.actor()

        def stuck(a):
            raise GitHubError(422, "POST", "repos/acme/app/issues/1/labels", "Validation Failed")
        actor.stuck = stuck
        actor.run({"actions": [{"type": "stuck", "repo": "app", "number": 1}]})
        self.assertEqual((actor.failed, actor.results[0][0]), (1, "stuck failed"))


class Status(unittest.TestCase):
    def test_no_plan_leaves_the_status_issue_as_it_was(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out):
            self.assertEqual(status_script.update(os.path.join(folder, "plan.json"), os.path.join(folder, "feed.json")), 0)
        self.assertIn("No plan this tick", out.getvalue())


class WorkRun(unittest.TestCase):
    def test_each_step_waits_its_own_time(self):
        self.assertEqual((work_script.LIMIT_WAITS["finish"], work_script.LIMIT_WAITS["kept"]), (70 * 60, 70 * 60))
        self.assertEqual((work_script.LIMIT_WAITS["preflight"], work_script.LIMIT_WAITS["prepare"]), (930, 930), "as long before the reset as a start may be made without the reserve")
        self.assertEqual(work_script.LIMIT_WAITS["verify"], 17 * 60, "the writer has committed: checking its commits waits for the allowance")
        self.assertEqual(work_script.LIMIT_WAITS["review"], 15 * 60, "the gate has answered: its verdict waits for the allowance")
        seen = {}

        def step():
            seen["wait"] = GitHub.default_limit_wait
            return 0
        with mock.patch.dict(work_script.COMMANDS, {"finish": step}):
            self.assertEqual(work_script.main(["finish"]), 0)
        self.assertEqual((seen["wait"], GitHub.default_limit_wait), (4200, 0.0))

    def test_checking_the_commits_waits_within_its_jobs_limit(self):
        """2026-12-25, 03:51 to 04:01 PT: nine runs that had written for 9 to 45 minutes failed on the first read of the
        job that checks the commits, the hour's allowance spent, and their writers ran again after 04:20. Its wait and
        three minutes of the check's own work (at most 120 seconds in the week to then) fit the job's limit as work.yml
        has it: neither is raised without the other."""
        import re
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        job = text[text.index("    name: Check the commits\n"):]
        head = job[:job.index("    steps:")]
        minutes = int(re.search(r"\n    timeout-minutes: (\d+)", head).group(1))
        self.assertLessEqual(work_script.LIMIT_WAITS["verify"] + 3 * 60, minutes * 60)
        self.assertIn("runs-on: ${{ inputs.runner }}", head, "the runners a run's light jobs share, never a ghost's shell")

    def test_a_review_the_limit_cut_names_the_allowance(self):
        outputs = {}

        def review():
            raise refused("repos/acme/agents/issues/2755/comments")
        with mock.patch.dict(work_script.COMMANDS, {"review": review}), \
                mock.patch.object(work_script.runtime, "set_output", lambda k, v: outputs.__setitem__(k, v)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(work_script.main(["review"]), 1)
        self.assertEqual(outputs, {"cause": "github_allowance", "reset": "20261201T173000Z"},
                         "publish names it, never 'the reviewer could not answer', and when GitHub said it comes back")

    def test_a_publish_the_limit_cut_takes_its_start_back(self):
        control = FakeGitHub()
        control.state_issue("Runs", 3, [])

        def finish():
            raise refused("repos/acme/app/pulls")
        # The real `finish` clears TAKEN_BACK as it starts. This stand-in doesn't, and another test may have left it set.
        with mock.patch.dict(work_script.COMMANDS, {"finish": finish}), \
                mock.patch.object(work_script, "TAKEN_BACK", [False]), \
                mock.patch.object(work_script, "setup", lambda: (fx.cfg(), {"repo": "app", "issue": 7, "epoch": fx.EPOCH})), \
                mock.patch.object(work_script.runtime, "github_from_env", lambda name, limit_wait=None: control), \
                mock.patch.object(work_script.runtime, "now", lambda: fx.NOW), \
                mock.patch.object(work_script.runtime, "run_id", lambda: 4242), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(work_script.main(["finish"]), 1)
        (line,) = [entry[3] for entry in control.log if entry[0] == "comment"]
        self.assertIn("refund", line)
        self.assertIn("GitHub's allowance ran out before the run could publish and record; this start does not count", line)
        self.assertIn("The start was taken back", out.getvalue())

    def test_the_record_says_how_long_it_waited(self):
        self.assertEqual(github.waited_words(0), "")
        self.assertEqual(github.waited_words(30), "waited 1 minute for GitHub's allowance")
        self.assertEqual(github.waited_words(37 * 60), "waited 37 minutes for GitHub's allowance")


if __name__ == "__main__":
    unittest.main()
