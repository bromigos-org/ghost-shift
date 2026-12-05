import unittest
from unittest import mock

import fake_github as fx
import test_groom as tg
import test_keeper as tk
from agentlib import planner


class BuilderHandoffs(unittest.TestCase):
    def setUp(self):
        self.fixture = tg.Planned()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.row = tg.row(21, name="Builder: Repair the parser", system=True, key="builder/app/7",
                          labels=["agent-filed", "for:coordinator", "repo:app"],
                          description_html="<p>app#7 exhausted its attempts. Resume the saved branch and inspect the parser failure.</p>",
                          updated_at=fx.ago(hours=25))
        self.policy = tg.pol(tg.GROOM + tk.KEEP)

    def plan(self, row=None, requests=()):
        with mock.patch.object(planner._Planner, "keep_evidence_pulls", return_value=[]), \
                mock.patch.object(planner._Planner, "groom_pulls", return_value={}):
            return planner.build_plan(self.fixture.cfg, self.fixture.gh, fx.NOW, 2, (),
                                      plane=tg.document(self.row if row is None else row),
                                      ghost_policy={"policy": self.policy, "autostart": True},
                                      lead={"policy": self.policy, "requests": list(requests), "autostart": True})

    def test_generated_handoff_text_reaches_the_keeper_after_the_quiet_period(self):
        self.assertEqual(self.plan(dict(self.row, updated_at=fx.ago(hours=23)))["keeper_queue"], [])
        (card,) = self.plan()["keeper_queue"]
        self.assertEqual(card["text"], "app#7 exhausted its attempts. Resume the saved branch and inspect the parser failure.")
        self.assertFalse(card["may_take"])

    def test_exact_system_builder_handoffs_cannot_be_handed_to_the_ghost_queue(self):
        for key in ("builder/app/7", "unstick/app/7", "unstick/app/7/follow", "unstick/app/7/follow2"):
            with self.subTest(key=key):
                request = tk.request(card="ACME-21", verdict="agent", lane="coordinator", body="An engineer can repair the parser.")
                plan = self.plan(dict(self.row, key=key), [request])
                self.assertEqual([a for a in plan["actions"] if a["type"] == "keep"], [])
                self.assertEqual([r["rule"] for r in plan["lead_results"]], ["keep.builder"])
                self.assertEqual(self.fixture.filed(plan), [])

    def test_other_coordinator_cards_keep_the_existing_queue_route(self):
        for over in ({"system": False}, {"key": "builder/app/7/follow"}, {"key": "ghost/app/7"},
                     {"key": "unstick/app/7/follow1"}, {"name": "Repair the parser"}):
            with self.subTest(over=over):
                request = tk.request(card="ACME-21", verdict="agent", lane="coordinator", body="An engineer can repair the parser.")
                plan = self.plan(dict(self.row, **over), [request])
                (action,) = [a for a in plan["actions"] if a["type"] == "keep"]
                self.assertEqual((action["verdict"], action["lane"]), ("agent", "queue"))

    def test_restored_builder_is_reconsidered_after_a_false_handoff(self):
        self.fixture.gh.state_issue("Keeper", 77, [tk.line(card="ACME-21", verdict="agent", lane="queue",
                                                         request="d" * 32, at=fx.ago(hours=7))])
        (card,) = self.plan()["keeper_queue"]
        self.assertEqual((card["card"], card["last"]["verdict"], card["may_take"]), ("ACME-21", "agent", False))
        self.assertEqual(self.plan(dict(self.row, system=False))["keeper_queue"], [])
        self.fixture.gh.state_issue("Keeper", 77, [tk.line(card="ACME-21", verdict="agent", lane="queue",
                                                         request="d" * 32, at=fx.ago(hours=1))])
        self.assertEqual(self.plan()["keeper_queue"], [])

    def test_a_verified_merged_change_can_still_settle_the_builder_card(self):
        pull = self.fixture.gh.add_pull("app", 40, 7)
        pull["merged_at"] = fx.ago(hours=2)
        request = tk.request(card="ACME-21", verdict="done", evidence="app#40", body="The parser repair shipped in app#40.")
        plan = self.plan(requests=[request])
        (action,) = [a for a in plan["actions"] if a["type"] == "keep"]
        self.assertEqual((action["verdict"], action["evidence"]), ("done", "app#40"))
