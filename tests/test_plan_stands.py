"""Plan's own deadline after its last decision (scripts/plan.py `stands`; docs/how-it-works.md, "Plan's own deadline").

2026-12-27, 16:51 PT: a round decided 26 starts and 18 promotions, ran past 750 s while it read what only the screens show,
and threw all of it away. The decisions stand now; what the deadline cut is named and made again by the next round. A deadline
before the last decision, or GitHub's allowance spent at any time, is no plan, as before."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

import plan as plan_script
import status as status_script
from agentlib import feed, ledgerread, plancost, planner
from agentlib.github import OutOfTime, RateLimited

import test_keeper
from test_plan_alone import Clock
from test_plan_cost import busy_org

# The parts of the report the deadline may cut (`_Planner.shown`): Act, the start marks, the lead's and the trackers' answers read none of them.
SHOWN = {"next_up", "lead_decided", "ask_outcomes", "tracker_lanes", "owner_list", "ghosts", "triage", "size_queue", "keeper_readings", "lead_may",
         "unstick", "unstick_lines", "ghost_messages", "card_edges", "keeper_lines", "keeper", "stalled", "unshown"}
DECIDED = [("merge", "web"), ("work", "app"), ("work", "lib")]


def cut(gh, error=None):
    """From here on GitHub is asked nothing: every read is refused, as past the deadline."""
    gh.exhausted = error or OutOfTime(0, "GET", "repos/acme/control/actions/runs/1", "Plan's own deadline passed", float("inf"))

    def refused(*args, **kwargs):
        raise gh.exhausted
    for name in dir(gh):
        if not name.startswith("_") and callable(getattr(gh, name)):
            setattr(gh, name, refused)


def cut_when_decided(gh, error=None):
    decided = plancost.Clock.decided

    def then(clock):
        decided(clock)
        cut(gh, error)
    return mock.patch.object(plancost.Clock, "decided", then)


def asks(self):
    return self.gh.workflow_run(self.org, self.control, 1)


class Step(unittest.TestCase):
    """The Plan step as the tick runs it."""

    def run_plan(self, *patches, gh=None):
        gh, out = gh or busy_org(), io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), contextlib.ExitStack() as stack:
            for patch in (mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": "77", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                                       "GITHUB_OUTPUT": os.path.join(folder, "output"), "AGENT_ACCOUNT_COUNT": "2", "AGENT_LANE": fx.cfg().lane}),
                          mock.patch.dict(ledgerread.AWAY, clear=True),        # what a test of another module may have left
                          mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh),
                          mock.patch.object(plan_script.config, "load", lambda path=None: fx.cfg()),
                          mock.patch.object(plan_script, "datetime", Clock), mock.patch.object(plan_script.runtime, "now", lambda: NOW),       # a reader looks at this month and the last: the ledgers here are November's
                          mock.patch.object(plan_script.policies, "load", lambda *a: test_keeper.pol()),        # never this business's own
                          mock.patch.object(plan_script.schedules, "load_all", lambda path: []),
                          mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None),
                          mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), *patches):
                stack.enter_context(patch)
            code = plan_script.main(["--out", os.path.join(folder, "plan.json")])

            def read(name):
                try:
                    with open(os.path.join(folder, name), encoding="utf-8") as handle:
                        return handle.read()
                except FileNotFoundError:
                    return ""
            plan, cost = read("plan.json"), json.loads(read(plan_script.COST_FILE))
            return code, json.loads(plan) if plan else None, cost, out.getvalue(), read("output").splitlines(), read("summary"), bool(read(plan_script.KEPT_OUT))

    def stands(self, *patches, gh):
        code, plan, cost, said, outputs, summary, kept = self.run_plan(*patches, gh=gh)
        self.assertEqual((code, cost["outcome"], kept), (0, "ok", True))
        _code, whole, _cost, _said, as_whole, _summary, _kept = self.run_plan()
        self.assertEqual([(a["type"], a["repo"], a["why"]) for a in plan["actions"]], [(a["type"], a["repo"], a["why"]) for a in whole["actions"]])
        self.assertEqual(sorted((a["type"], a["repo"]) for a in plan["actions"]), DECIDED)
        self.assertEqual(outputs, as_whole, "the write token's repositories and the number of actions")
        self.assertEqual(plan["unshown"][-1], "the status feed")
        words = f"after every decision was made, so the plan stands and is acted on. Left out, for the next round to show: {', '.join(plan['unshown'])}."
        self.assertIn(words, said)
        self.assertIn(words, summary)
        self.assertNotIn("Out of time", said)
        return plan, cost

    def test_past_the_deadline_in_the_report_the_plan_stands_and_says_what_it_left_out(self):
        gh = busy_org()
        plan, cost = self.stands(cut_when_decided(gh), mock.patch.object(planner._Planner, "next_up", asks), gh=gh)
        self.assertEqual(plan["unshown"], ["what comes next", "the status feed"])
        self.assertEqual(plan["status"]["unread"], ["*"], "no card is taken for a closed one")
        self.assertEqual(plan["next_up"], {})
        self.assertNotIn("shipped", cost["phases"], "the hour's read of what shipped is not spent on a client that refuses")

    def test_past_the_deadline_in_the_feeds_reads_too(self):
        gh, collect = busy_org(), feed.collect

        def late(made):
            cut(gh)
            return collect(made)
        plan, _cost = self.stands(mock.patch.object(plan_script.feed, "collect", late), gh=gh)
        self.assertEqual(plan["unshown"], ["the status feed"])

    def test_in_time_nothing_is_left_out(self):
        _code, plan, cost, said, _outputs, _summary, _kept = self.run_plan()
        self.assertEqual((cost["outcome"], plan.get("unshown")), ("ok", None))
        self.assertNotIn("the plan stands", said)

    def test_a_deadline_before_the_last_decision_is_no_plan(self):
        """The phases take a refused read as a warning and go on: the round is half read, however many starts it had decided."""
        gh = busy_org()

        def late(self):
            cut(gh)
            asks(self)
        code, plan, cost, said, outputs, _summary, kept = self.run_plan(mock.patch.object(planner._Planner, "person_merges", late), gh=gh)
        self.assertEqual((code, plan, cost["outcome"], kept), (0, None, "out_of_time", True))
        self.assertIn("Out of time", said)
        self.assertEqual(outputs, ["write_repos=", "actions=0"])

    def test_githubs_allowance_spent_after_the_last_decision_is_still_no_plan(self):
        """Act writes with the same allowance: it would be refused too."""
        for patches in ((), (mock.patch.object(planner._Planner, "next_up", asks),)):
            gh = busy_org()
            refused = RateLimited(403, "GET", "repos/acme/app/pulls", "API rate limit exceeded for installation ID 1.", NOW.timestamp() + 600)
            _code, plan, cost, _said, outputs, _summary, _kept = self.run_plan(cut_when_decided(gh, refused), *patches, gh=gh)
            self.assertEqual((plan, cost["outcome"]), (None, "no_allowance"))
            self.assertEqual(outputs, ["write_repos=", "actions=0"])


class Report(unittest.TestCase):
    """What the report still feeds when the deadline cuts it."""

    def made(self, late: bool) -> dict:
        self.gh = busy_org()
        self.gh.state_issue("Keeper", 77, [test_keeper.line(card="app#7")])
        policy = test_keeper.pol()
        # The run checks of these lines are asked for by the report first, as when the keeper's step gave way.
        with cut_when_decided(self.gh) if late else contextlib.nullcontext(), mock.patch.object(planner._Planner, "handle_keep", lambda self: None):
            before = planner._Planner.report

            def report(planning):
                planning._run_cache.clear()
                planning.__dict__.pop("_lead_line_ok", None)
                return before(planning)
            with mock.patch.object(planner._Planner, "report", report):
                return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                          lead={"requests": [], "policy": policy, "autostart": True}, clock=plancost.Clock(self.gh))

    def test_everything_act_and_the_later_steps_read_is_the_same(self):
        whole, late = self.made(False), self.made(True)
        self.assertEqual(len(whole["keeper_lines"]), 1)
        self.assertEqual((late["keeper_lines"], late["keeper"]), ([], {}))
        for name in ("the card keeper's lines", "the card keeper's word on each card"):
            self.assertIn(name, late["unshown"])
        self.assertEqual([said for said in whole["warnings"] if said not in late["warnings"]], [])
        for key in (set(whole) | set(late)) - SHOWN - {"warnings"}:
            self.assertEqual(json.dumps(late.get(key), default=str), json.dumps(whole.get(key), default=str), key)
        self.assertEqual(sorted((a["type"], a["repo"]) for a in late["actions"]), DECIDED)

    def test_no_later_step_reads_a_part_that_may_be_cut(self):
        """Act, the starts after it, the lead's and the trackers' steps, by their text. The one exception is what came of
        VECTOR's asks: an ask not answered stays asked, and the next round answers it."""
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        for script in ("act.py", "next_starts.py", "lead_tick.py", "tickets_tick.py"):
            with open(os.path.join(root, script), encoding="utf-8") as handle:
                text = handle.read()
            found = {key for key in SHOWN if any(f'{plan}{read}"{key}"' in text for plan in ("plan", "plan or {})", "_read(plan_path)") for read in (".get(", "["))}
            self.assertEqual(found - {"ask_outcomes"}, set(), script)


class Screens(unittest.TestCase):
    def test_a_cut_plan_leaves_the_status_issue_and_still_writes_its_ledgers(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as said, contextlib.ExitStack() as stack:
            path, feed_path = os.path.join(folder, "plan.json"), os.path.join(folder, "feed.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"actions": [], "unshown": ["the status feed"]}, handle)
            wrote = [stack.enter_context(mock.patch.object(status_script, name)) for name in ("acts_on_digests", "findings_ledger", "capped_items", "old_grants")]
            for patch in (mock.patch.object(status_script.config, "load", lambda path=None: fx.cfg()), mock.patch.object(status_script.runtime, "require_control_repo"),
                          mock.patch.object(status_script.runtime, "github_from_env"), mock.patch.object(status_script.schedules, "load_all", lambda path: [])):
                stack.enter_context(patch)
            built = stack.enter_context(mock.patch.object(status_script.feed, "build"))
            self.assertEqual(status_script.update(path, feed_path), 0)
            self.assertEqual([step.call_count for step in wrote], [1, 1, 1, 1])
            self.assertFalse(built.called or os.path.exists(feed_path))
        self.assertIn("the Status issue is left as it was", said.getvalue())


if __name__ == "__main__":
    unittest.main()
