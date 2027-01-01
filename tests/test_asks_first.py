"""What was asked of the lead as a ticket is filed before the tick's Plan, and by a tick that runs none
(scripts/asks_first.py; docs/lead.md, "Tickets")."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub
from test_lead_tickets import POLICY, cfg, ticket

import asks_first
import lead_tick
import tick_turn
import tickets_tick
from agentlib import ledgerwrite, planner, policy, runtime, trackeritems


class AsksFirst(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir, self.gh = folder.name, FakeGitHub()
        self.made, self.told, self.turn, self.broker_down, self.takes_items = [], [], True, False, True
        self.policy, self.tracker = POLICY, self.items_made

    def leave(self, *requests):
        with open(os.path.join(self.dir, "lead.json"), "w", encoding="utf-8") as handle:
            json.dump({"requests": list(requests), "accounts": [1, 2]}, handle)

    def left(self):
        with open(os.path.join(self.dir, "lead.json"), encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(document["accounts"], [1, 2], "the rest of the file is as it was")
        return [r["request_id"] for r in document["requests"]]

    def items_made(self, _url, _path, body, _most):
        items = json.loads(body)["items"]
        self.made += items
        return 200, {"schema": 1, "results": [{"key": i["key"], "result": "created", "ref": f"ACME-{40 + n}"} if self.takes_items
                                              else {"key": i["key"], "result": "failed", "why": "slow"} for n, i in enumerate(items, 1)]}

    def answer(self, _broker, _method, path, _identity, body=None, max_bytes=0):
        if self.broker_down:
            return 503, {}
        self.assertEqual(path, "/v1/lead/results", "nothing but the asks' answers: not how many tickets wait, not the accounts' limits")
        self.told += json.loads(body)["results"]
        return 200, {}

    def run_step(self):
        env = {"AGENT_BROKER_URL": "http://broker:8080", "GITHUB_REPOSITORY": "acme/control", "AGENTS_ENABLED": "true", "GITHUB_RUN_ID": str(fx.TICK_RUN),
               "GITHUB_STEP_SUMMARY": "", "GITHUB_OUTPUT": ""}
        out = io.StringIO()
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
            for patch in (mock.patch.dict(os.environ, env), mock.patch.object(asks_first.config, "load", lambda *a: cfg()),
                          mock.patch.object(policy, "load", lambda *a: self.policy), mock.patch.object(runtime, "github_from_env", lambda name: self.gh),
                          mock.patch.object(runtime, "now", lambda: NOW), mock.patch.object(tick_turn, "turn", lambda c: (self.turn, "The other side's tick counts.")),
                          mock.patch.object(tickets_tick, "_call", self.tracker), mock.patch.object(lead_tick, "_call", self.answer),
                          mock.patch.object(lead_tick, "_identity", lambda b: "id"), mock.patch.object(lead_tick, "_broker", lambda c: "http://broker:8080")):
                stack.enter_context(patch)
            self.assertEqual(asks_first.main([self.dir]), 0)
        self.assertEqual(sorted(os.listdir(self.dir)), ["lead.json"], "its own files are gone")
        self.said = out.getvalue()
        return self.said

    def lines(self):
        return [entry for entry in self.gh.log if "agent-tracker-item" in str(entry)]

    def test_an_ask_is_a_ticket_and_answered_before_the_plan(self):
        start = {**ticket(2), "kind": "fix", "repo": "app"}
        self.leave(ticket(), start)
        said = self.run_step()
        self.assertEqual([i["key"] for i in self.made], [f"lead/{1:032x}"], said)
        self.assertEqual(self.told, [{"request_id": f"{1:032x}", "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "ref": "ACME-41"}])
        self.assertEqual(len(self.lines()), 1, "its line in the Tracker ledger, before the item")
        self.assertEqual(self.left(), [f"{2:032x}"], "the plan decides the rest, and not this one again")
        self.assertIn("Of 1 ask(s) for a ticket, 1 done", said)

    def test_on_the_forge_the_control_repository_is_asked_where_it_lives(self):
        """There the job has no token of GitHub's, and the client it gets refuses every call: the ask waited for Plan (agents, 2026-12-27)."""
        lives, self.gh = self.gh, runtime.OnTheForge("this run is on the lab forge and has no GitHub token in CONTROL_TOKEN")
        given = []

        def by_home(gh, _cfg, identity=None, **more):
            given.append((gh, identity, "writer" in more))
            return lives

        self.leave(ticket())
        lives.over = lambda _gh: lives
        with mock.patch.object(asks_first.homes, "by_home", by_home), mock.patch.object(asks_first.act, "homes_now", lambda: None):     # Act takes its own the same way
            self.run_step()
        self.assertEqual(given[0], (self.gh, asks_first.act.this_job, True))
        self.assertEqual([r["outcome"] for r in self.told], ["filed"], self.said)
        self.assertEqual(self.left(), [])

    def test_nobody_asked_and_nothing_is_read(self):
        self.leave({**ticket(), "kind": "fix", "repo": "app"})
        self.run_step()
        self.assertEqual((self.gh.log, self.gh.calls if isinstance(self.gh.calls, int) else 0, self.left()), ([], 0, [f"{1:032x}"]))

    def test_the_tick_that_does_not_count_files_nothing(self):
        self.leave(ticket())
        self.turn = False
        self.run_step()
        self.assertEqual((self.made, self.told, self.lines(), self.left()), ([], [], [], [f"{1:032x}"]))

    def test_policy_decides_as_in_a_plan(self):
        self.leave(ticket(agreement="split"))
        self.run_step()
        self.assertEqual([(r["outcome"], r["rule"]) for r in self.told], [("never", "readings-split")])
        self.assertEqual((self.made, self.left()), ([], []))
        # The day is full: it waits for the plan, which says so on the Status issue.
        self.told.clear()
        self.policy = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\ntracker_items:\n  enabled: true\n  per_intake: 2\n  per_day: 1\n')
        self.leave(ticket(1, source={"intake_id": "1" * 32}), ticket(2, source={"intake_id": "2" * 32}))
        self.run_step()
        self.assertEqual([i["key"] for i in self.made], [f"lead/{1:032x}"])
        self.assertEqual(self.left(), [f"{2:032x}"])

    def test_one_in_the_ledger_already_is_the_plans(self):
        made = trackeritems.item(f"lead/{1:032x}", "BROMI", "Look into zero plan clicks on pricing", "x")
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "lead:" + "b" * 32, fx.TICK_RUN, made, "n"), user=ACTIONS_BOT,
                                                      at=fx.ago(minutes=20))])
        self.leave(ticket())
        self.run_step()
        self.assertEqual((self.made, self.told, self.lines(), self.left()), ([], [], [], [f"{1:032x}"]))

    def test_what_stops_halfway_is_never_filed_twice(self):
        """The line is written and the tracker or the broker doesn't answer: this tick's plan leaves it alone, and the next tick's
        finds the line, sends the item again under its key and answers."""
        for down in ("items", "results"):
            with self.subTest(down=down):
                self.setUp()
                self.takes_items, self.broker_down = down != "items", down == "results"
                self.leave(ticket())
                self.run_step()
                self.assertEqual((len(self.lines()), self.told, self.left()), (1, [], []), self.said)
                self.gh.state_issue("Tracker", 9, [fx.comment(self.lines()[0][3], user=ACTIONS_BOT, at=fx.ago(minutes=5))])
                again = planner.build_plan(cfg(), self.gh, NOW, 2, (), lead={"requests": [ticket()], "policy": POLICY, "policy_error": "", "autostart": True})
                self.assertEqual([a for a in again["actions"] if a["type"] == "file_tracker_item"], [], "the next plan finds the line")
                self.assertEqual([(r["outcome"], r["tracker_key"]) for r in again["lead_results"]], [("filed", f"lead/{1:032x}")])
                self.assertEqual([i["item"]["key"] for i in again["tracker_resend"]], [f"lead/{1:032x}"], "sent again under the same key: made once")

    def test_a_ledger_that_cannot_be_written_leaves_the_ask_to_the_plan(self):
        """No line, no item: an item nobody wrote down could be made twice."""
        self.leave(ticket())
        with mock.patch.object(ledgerwrite, "append", side_effect=ledgerwrite.NotWritten("the store is away")):
            self.run_step()
        self.assertEqual((self.made, self.told, self.left()), ([], [], [f"{1:032x}"]))

    def test_a_lab_that_is_away_costs_seconds(self):
        self.leave(ticket())

        def hangs(*_a):
            time.sleep(20)
        with mock.patch.object(asks_first, "DEADLINE_SECONDS", 1), mock.patch.object(asks_first, "AGAIN_SECONDS", 1):
            began = time.monotonic()
            self.tracker = hangs
            self.run_step()
        self.assertLess(time.monotonic() - began, 8)
        self.assertEqual((len(self.lines()), self.left()), (1, []), "its line is written: the next tick sends the item and answers")

    def test_a_policy_that_does_not_load_leaves_all_to_the_plan(self):
        self.leave(ticket())
        self.policy = None
        self.run_step()
        self.assertEqual((self.made, self.told, self.left()), ([], [], [f"{1:032x}"]))


if __name__ == "__main__":
    unittest.main()
