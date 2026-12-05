"""Stop, pause and resume as orders, the engine's side (docs/sessions.md,
"Orders"): the run's supervisor carries out the newest order (stop ends the
CLI's process group and says so for the finish job; pause holds the ghost
at its next tool call through the hold hook; resume lets it go), says what
it did, and never types into anything; the tick takes the start label off
for a stop and starts no paused ticket; the switch and the honest words of
the capability."""

import json
import os
import tempfile
import threading
import time
import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

import act
import ghosts_hold_hook as hold
from agentlib import choices, config, orders, planner, sessions
from agentlib.github import ACTIONS_BOT

ORDER = "cho_" + "q" * 26


class FakeProcess:
    pid = 0

    def __init__(self):
        self.killed = False


class Supervisor(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = os.path.join(self.dir.name, "out")
        os.makedirs(self.out)
        self.calls, self.pages, self.killed = [], [], []

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET":
            return (200, {"orders": self.pages.pop(0)}) if self.pages else (403, {})
        return 200, {"run_state": "done"}

    def supervise(self):
        s = orders.Supervisor({"grant": "G" * 43, "url": "http://127.0.0.1:9"}, self.dir.name, self.out, until=time.time() + 600, call=self.call,
                              sleep=lambda _s: None, kill=self.killed.append)
        return s

    def test_stop_ends_the_cli_and_says_so_for_the_finish_job(self):
        self.pages = [[{"order_id": ORDER, "order": "stop"}]]
        s = self.supervise()
        process = FakeProcess()
        s.attach(process)
        s.start()
        s._thread.join(5)
        self.assertEqual(self.killed, [process])
        with open(os.path.join(self.out, orders.STOPPED_FILE)) as handle:
            self.assertEqual(json.load(handle)["order_id"], ORDER)
        (done,) = [c for c in self.calls if c[0] == "POST"]
        self.assertEqual(done[1], f"/v1/session/orders/{ORDER}/done")
        self.assertIn("Stopped at", done[2]["line"])
        self.assertIn("checks and review", done[2]["line"])

    def test_a_stop_before_the_cli_runs_ends_it_as_it_starts(self):
        s = self.supervise()
        s.carry_out({"order_id": ORDER, "order": "stop"})
        process = FakeProcess()
        s.attach(process)
        self.assertEqual(self.killed, [process])

    def test_pause_holds_at_the_next_tool_call_and_resume_lets_it_go(self):
        s = self.supervise()
        line = s.carry_out({"order_id": ORDER, "order": "pause"})
        self.assertIn("holds before its next step", line)
        self.assertTrue(hold.held(s.hold_path))
        released = []
        thread = threading.Thread(target=lambda: released.append(hold.wait(s.hold_path, sleep=lambda _s: time.sleep(0.05))))
        thread.start()
        time.sleep(0.3)
        self.assertFalse(released, "held while paused")
        self.assertIn("goes on", s.carry_out({"order_id": ORDER, "order": "resume"}))
        thread.join(5)
        self.assertTrue(released)
        self.assertFalse(hold.held(s.hold_path))

    def test_a_pause_never_outlasts_the_run(self):
        s = self.supervise()
        s.until = time.time() - 1
        s.carry_out({"order_id": ORDER, "order": "pause"})
        self.assertFalse(hold.held(s.hold_path), "past the run's time it no longer holds")

    def test_only_the_newest_and_a_refused_grant_ends_the_watch(self):
        self.pages = [[{"order_id": ORDER, "order": "pause"}, {"order_id": "cho_" + "p" * 26, "order": "resume"}]]
        s = self.supervise().start()
        s._thread.join(5)
        self.assertEqual([d[0] for d in s.done], ["resume"])
        self.assertFalse(s._thread.is_alive(), "a 403 (the grant gone) ends it")
        s.close()


def queued(kind, issue="acme/app#7"):
    return {"choices": [{"choice_id": ORDER, "choice": kind, "issue": issue, "brief": None, "anchor": "github:101#7", "session_id": "ses_x"}]}


def ledger(kind, issue=7):
    at = fx.ago(minutes=30)
    return {"user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
            "body": choices.comment("cho_" + kind[0] * 26, kind, "app", issue, fx.TICK_RUN, None, None, choices.LINES[kind])}


class Tick(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.repos[-1]["id"] = 101

    def plan(self, doc=None):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), choices=doc)

    def test_an_order_is_carried_out_on_an_open_ticket(self):
        self.gh.add_issue("app", 7)
        for kind in choices.ORDER_KINDS:
            (a,) = [a for a in self.plan(queued(kind))["actions"] if a["type"] == "choice"]
            self.assertEqual((a["kind"], a["line"]), (kind, choices.LINES[kind]))
        p = self.plan(queued("stop", issue="acme/app#99"))
        self.assertEqual(p["choice_outcomes"][0]["state"], "refused", "a closed ticket")

    def test_a_paused_ticket_does_not_start_until_resumed(self):
        self.gh.add_issue("app", 7)
        self.assertTrue([a for a in self.plan()["actions"] if a["type"] == "work"])
        self.gh.state_issue("Choices", 30, [ledger("pause")])
        p = self.plan()
        self.assertFalse([a for a in p["actions"] if a["type"] == "work"])
        self.assertIn("paused", json.dumps(p["waiting"]))
        resume = ledger("resume")
        resume["created_at"] = resume["updated_at"] = fx.ago(minutes=10)
        self.gh.control_issues.clear()
        self.gh.state_issue("Choices", 30, [ledger("pause"), resume])
        self.assertTrue([a for a in self.plan()["actions"] if a["type"] == "work"])

    def test_stop_takes_the_start_label_off(self):
        actor = act.Actor(fx.cfg(), self.gh, self.gh, "main")
        actor.choice({"type": "choice", "repo": "app", "issue": 7, "choice_id": ORDER, "brief": None, "labels": ["agent-ready"], "kind": "stop",
                      "line": choices.LINES["stop"]})
        self.assertIn(("remove_label", "app", 7, "agent-ready"), [tuple(e[:4]) for e in self.gh.log])
        self.assertEqual(actor.choice_outcomes, [{"choice_id": ORDER, "state": "done", "line": choices.LINES["stop"]}])


class Switch(unittest.TestCase):
    def test_off_unless_a_business_turns_it_on(self):
        self.assertFalse(config.parse(fx.BUSINESS).sessions_orders, "the other company: off")
        self.assertTrue(config.parse(fx.BUSINESS + "sessions:\n  orders: true\n").sessions_orders)

    def test_the_capability_says_what_truly_happens(self):
        ctx = sessions.Context("bromigos", "acme", "control", "https://github.com", {"app": 101})
        off = ctx.capabilities("app", 1, False)["control"]
        self.assertEqual(off["state"], "elsewhere")
        self.assertIn("a run in progress finishes", off["say"])
        self.assertNotIn("to stop it", off["say"], "the old words said taking the label off stops it; it does not stop a run")
        ctx.orders = True
        on = ctx.capabilities("app", 1, False)["control"]
        self.assertEqual(on["state"], "available")
        self.assertIn("Stop ends the ghost's run now", on["say"])


if __name__ == "__main__":
    unittest.main()
