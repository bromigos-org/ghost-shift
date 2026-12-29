import copy
import json
import os
import tempfile
import unittest
from unittest import mock

import act
import session_tick
import fake_github as fx
from agentlib import feed, markers, sessions, storesources
from agentlib.github import GitHubError
import test_act_and_work as act_tests
import test_status as status_tests


class DispatchStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = fx.cfg()
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.actions = [act_tests.Act().work_action(attempt=1), {
            "type": "review", "repo": "app", "pr": 12, "sha": fx.SHA,
            "runner": "acme-lab", "account": 1, "task_hash": "", "epoch": "0", "why": "review ready",
        }]
        self.plan = {
            "generated_at": markers.iso(fx.NOW), "actions": self.actions, "waiting": [], "warnings": [],
            "active_runs": {"work": [], "review": []}, "accounts": {"count": 2, "limited": {}},
            "ready_held": {"ready": 1, "started": 1, "held": {}, "line": "1 ready, 1 started this tick"},
            "fleet": {"slots": {"in_use": 1, "capacity": 3}},
            "status": {"items": [status_tests.ThisTick().item(7), status_tests.ThisTick().item(12, (), True, 8)],
                       "merged": [], "merged_complete": True, "warnings": []},
        }

    def run_act(self) -> act.Actor:
        actor = act.Actor(self.cfg, self.gh, self.gh, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run(self.plan)
        return actor

    def build_feed(self) -> dict:
        return feed.build(self.cfg, self.gh, self.plan, [], fx.NOW, run_id=fx.TICK_RUN)

    def test_ledger_403_never_reports_selected_work_or_review_as_active(self) -> None:
        blocker = "403 Commenting is disabled on issues with more than 2500 comments"
        self.gh.fail["comment"] = GitHubError(403, "POST", "fixture", blocker[4:])
        self.gh.run_ledger(fx.started("app", 7, at=fx.ago(hours=1)))

        self.run_act()
        document = self.build_feed()

        self.assertEqual(self.gh.did("dispatch"), [])
        self.assertEqual(document["working"], [])
        self.assertEqual({e["issue"]: (e["lane"], e["why"]) for e in document["waiting"]},
                         {7: ("waiting", blocker), 8: ("waiting", blocker)})
        self.assertEqual(document["ready_held"]["started"], 0)
        event = storesources.fleet_events("example", fx.TICK_RUN, fx.NOW, self.plan, "failure", None)[0]
        self.assertEqual((event["payload"]["started"], event["payload"]["slots"]["in_use"]), (0, 0))

    def test_selected_actions_without_act_are_waiting_for_dispatch(self) -> None:
        document = self.build_feed()

        self.assertEqual(document["working"], [])
        self.assertEqual([(e["issue"], e["phrase"]) for e in document["waiting"]],
                         [(7, "Selected · dispatch unconfirmed"), (8, "Selected · dispatch unconfirmed")])

    def test_successful_dispatch_is_queued_until_a_workflow_is_observed(self) -> None:
        self.run_act()

        document = self.build_feed()

        self.assertEqual(len(self.gh.did("dispatch")), 2)
        self.assertEqual(document["working"], [])
        self.assertEqual([e["phrase"] for e in document["waiting"]], ["Queued · awaiting workflow", "Queued · awaiting workflow"])
        self.assertEqual(document["ready_held"]["started"], 1)

    def test_starts_refused_for_the_allowance_give_their_slots_back(self) -> None:
        """2026-12-23: 22 starts planned and 21 of them refused, and the line said "40 of 40 in use", 5 at the work-slot limit."""
        starts = [dict(act_tests.Act().work_action(attempt=1), number=n, issue=n) for n in range(7, 11)]
        self.plan["status"]["items"] = [status_tests.ThisTick().item(n) for n in range(7, 11)]
        self.plan.update(actions=starts, fleet={"slots": {"in_use": 6, "capacity": 6}}, active_runs={"work": ["app#1", "app#2"], "review": []},
                         ready_held={"ready": 12, "started": 4, "held": {"queued-slots": 5, "queued-model": 3}, "line": "x"})
        with mock.patch.object(act.Actor, "allowance_kept", side_effect=["", "nearly gone", "nearly gone", "nearly gone"]):
            self.run_act()

        found = self.build_feed()["ready_held"]
        self.assertEqual((found["selected"], found["started"]), (4, 1))
        self.assertEqual(found["held"], {"queued-slots": 2, "queued-model": 3, "allowance": 6}, "3 refused, and 3 of the 5 have a free slot")
        self.assertEqual(sum(found["held"].values()) + found["started"], 12, "each ready ticket once")
        self.assertIn("12 ready, 4 selected, 1 dispatched this tick", found["line"])
        self.assertIn("6 not started: what is left of GitHub's allowance is kept for the runs going", found["line"])
        self.assertIn("Work slots after Act: 3 of 6 in use", found["line"])

    def test_observed_active_workflows_win_over_failed_selection(self) -> None:
        self.gh.fail["comment"] = GitHubError(403, "POST", "fixture", "ledger full")
        self.run_act()
        self.gh.runs = [dict(fx.run("work app#7 new a2"), id=7001),
                        dict(fx.run(f"review app#12 {fx.SHA}"), id=7002)]
        self.gh.jobs = {7001: [{"name": "Agent", "status": "in_progress"}],
                        7002: [{"name": "Review", "status": "in_progress"}]}

        document = self.build_feed()

        self.assertEqual({e["issue"]: e["phrase"] for e in document["working"]}, {7: "Writing", 8: "Reviewing"})
        self.assertEqual(document["waiting"], [])

    def test_observed_queued_workflows_are_not_working(self) -> None:
        self.plan["actions"] = []
        self.gh.runs = [dict(fx.run("work app#7 new a2", status="queued"), id=7001)]

        document = self.build_feed()

        self.assertEqual(document["working"], [])
        self.assertEqual([(e["issue"], e["phrase"], e["run_url"]) for e in document["waiting"]],
                         [(7, "Queued · awaiting runner", "https://github.com/acme/control/actions/runs/7001"),
                          # Its pull request is open and this plan did nothing with it: on a screen all the same.
                          (8, "Waiting · its pull request #12: this tick said nothing of it", None)])

    def test_working_label_without_active_run_waits_without_closing_work(self) -> None:
        self.plan["actions"] = []
        self.plan["waiting"] = [{"repo": "app", "number": 7, "kind": "working", "why": "marked working 5 min ago; waiting for its run"}]
        before = copy.deepcopy(self.plan)

        document = self.build_feed()

        self.assertEqual(document["working"], [])
        self.assertEqual(document["waiting"][0]["lane"], "waiting")
        self.assertIn("No active workflow observed", document["waiting"][0]["why"])
        self.assertEqual(self.plan, before)
        self.assertEqual(document["recent"], [])

    def test_failed_dispatch_reaches_session_state_as_waiting_with_blocker(self) -> None:
        self.gh.fail["comment"] = GitHubError(403, "POST", "fixture", "ledger full")
        self.run_act()
        document = self.build_feed()
        ctx = sessions.Context("example", fx.ORG, fx.CONTROL, "https://github.com", {"app": 10})

        events = sessions.feed_events(ctx, document)

        states = [e["payload"] for e in events if e["type"] == "state.changed"]
        self.assertEqual(len(states), 2)
        self.assertEqual({e["lane"] for e in states}, {"waiting"})
        self.assertTrue(all("403 ledger full" in e["phrase"] for e in states))

    def test_legacy_plan_does_not_claim_unconfirmed_starts_or_slot_usage(self) -> None:
        payload = storesources.fleet_events("example", fx.TICK_RUN, fx.NOW, self.plan, "success", None)[0]["payload"]
        self.assertNotIn("started", payload)
        self.assertNotIn("slots", payload)
        for malformed in ({"ready_held": "unread", "execution": [1], "fleet": "unread"},
                          {"fleet": {"slots": "unread"}, "execution": {"slots_in_use": True}}):
            payload = storesources.fleet_events("example", fx.TICK_RUN, fx.NOW, malformed, "success", None)[0]["payload"]
            self.assertNotIn("started", payload)
            self.assertNotIn("slots", payload)

    def test_post_dispatch_ledger_failure_preserves_accepted_dispatch(self) -> None:
        self.plan["actions"] = self.actions[:1]
        self.gh.dispatched_run = 7001
        comment = self.gh.comment

        def fail_receipt(*args, **kwargs):
            if self.gh.did("dispatch"):
                raise GitHubError(403, "POST", "fixture", "ledger full after dispatch")
            return comment(*args, **kwargs)

        with mock.patch.object(self.gh, "comment", side_effect=fail_receipt):
            actor = self.run_act()

        document = self.build_feed()
        self.assertGreater(actor.failed, 0)
        self.assertEqual(len(self.gh.did("dispatch")), 1)
        self.assertEqual(document["ready_held"]["started"], 1)
        self.assertEqual(document["waiting"][0]["phrase"], "Queued · awaiting workflow")
        self.assertTrue(document["waiting"][0]["run_url"].endswith("/7001"))

    def test_completed_dispatched_run_is_no_longer_queued(self) -> None:
        self.plan["actions"] = self.actions[:1]
        self.gh.dispatched_run = 7001
        self.run_act()
        self.gh.runs = [dict(fx.run("work app#7 new a2", status="completed"), id=7001)]

        document = self.build_feed()

        self.assertEqual(document["working"], [])
        self.assertEqual(document["waiting"][0]["phrase"], "Workflow finished · awaiting next plan")

    def test_act_file_handoff_keeps_confirmed_outcomes_for_the_session_adapter(self) -> None:
        self.gh.fail["comment"] = GitHubError(403, "POST", "fixture", "ledger full")
        with tempfile.TemporaryDirectory() as folder:
            plan_path, feed_path = os.path.join(folder, "plan.json"), os.path.join(folder, "feed.json")
            with open(plan_path, "w", encoding="ascii") as handle:
                json.dump(self.plan, handle)
            with (mock.patch.object(act.config, "load", return_value=self.cfg),
                  mock.patch.object(act.runtime, "require_enabled"), mock.patch.object(act.runtime, "require_control_repo"),
                  mock.patch.object(act.runtime, "github_from_env", return_value=self.gh),
                  mock.patch.object(act.ghosts_mod, "load", return_value=None), mock.patch.object(act, "GitHub", return_value=self.gh),
                  mock.patch.object(act.runtime, "summary"), mock.patch("builtins.print"),
                  mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "WRITE_TOKEN": "fixture", "ACT_OUTCOME": "failure"})):
                self.assertEqual(act.main([plan_path]), 1)
                with open(plan_path, encoding="ascii") as handle:
                    self.plan = json.load(handle)
                document = self.build_feed()
                with open(feed_path, "w", encoding="ascii") as handle:
                    json.dump(document, handle)
                session_tick.keep(plan_path, feed_path, folder)
            with open(os.path.join(folder, session_tick.INPUT_FILE), encoding="ascii") as handle:
                kept = json.load(handle)

        payload = storesources.fleet_events("example", fx.TICK_RUN, fx.NOW, kept["plan"], kept["act"], None)[0]["payload"]
        self.assertEqual((payload["started"], payload["slots"]["in_use"]), (0, 0))
        self.assertIn("1 selected, 0 dispatched", kept["plan"]["ready_held"]["line"])
        ctx = sessions.Context("example", fx.ORG, fx.CONTROL, "https://github.com", {"app": 10})
        states = [e["payload"] for e in sessions.feed_events(ctx, kept["feed"]) if e["type"] == "state.changed"]
        self.assertEqual(len(states), 2)
        self.assertTrue(all(e["lane"] == "waiting" and "403 ledger full" in e["phrase"] for e in states))
