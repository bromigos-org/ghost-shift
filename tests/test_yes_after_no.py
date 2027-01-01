"""A yes on a card, and the lead's no that was already on its way (docs/lead.md, "Triage"; docs/sessions.md, "Choices").

On 2026-12-26 a round wrote VECTOR's yes on two tickets and cancelled both in the same half hour, on the lead's older no.
No network.
"""

import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import act
import test_groom as tg
import test_plane as tp
import test_triage_lead as tl
from agentlib import choices, planner, triage
from agentlib.github import ACTIONS_BOT
from test_triage_backfill import tracker_line

CHOICE = "cho_" + "a" * 26
ITEM, REF = tp.uid(31), "ACME-31"
OLD_KEY = f"ghost/{fx.work_run('app', 7)}/gate/1"        # what the lead may know it by: the run that proposed it


class YesAfterNo(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.cfg = tp.cfg()

    def no(self, key, decision="decline", hours=1):
        return fx.comment(triage.comment(key, decision, "c" * 32, fx.TICK_RUN, "Shift doctor watches it already."), user=ACTIONS_BOT, at=fx.ago(hours=hours))

    def plan(self, row=None, closed=None, said=(), chosen="accept", written=None):
        self.gh.state_issue("Triage", 10, list(said))
        self.gh.state_issue("Ghost tickets", 9, [tl.lead_line(OLD_KEY)])
        self.gh.state_issue("Tracker", 11, [tracker_line(OLD_KEY)])
        if written:
            self.gh.state_issue("Choices", 30, [fx.comment(written, user=ACTIONS_BOT, at=fx.ago(minutes=30))])
        doc = tg.document(*([row] if row else []))
        doc["keep"] = True
        doc["projects"][0]["keep"] = {"cards": [], "closed": [closed] if closed else []}
        pol = tg.pol()
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": pol, "autostart": True}, lead={"requests": [], "policy": pol, "autostart": True},
                                  choices={"choices": [{"choice_id": CHOICE, "choice": chosen, "target": REF}]} if chosen else None)

    def cancels(self, plan):
        return [u for u in plan["plane_updates"] if u.get("state") == "group:cancelled"]

    def row(self, key=OLD_KEY):
        return tg.row(31, key=key, system=True, labels=["for:lead", "agent-filed"], state={"name": "Backlog", "group": "backlog"})

    def closed(self, group="cancelled", key=OLD_KEY):
        return {"id": ITEM, "ref": REF, "group": group, "key": key, "updated_at": fx.ago(minutes=20)}

    def test_a_no_is_not_carried_out_over_a_yes_of_the_same_round_whatever_it_is_named_by(self):
        for key in (f"plane/{ITEM}", OLD_KEY):
            with self.subTest(key=key):
                self.setUp()
                self.assertEqual(len(self.cancels(self.plan(self.row(), said=[self.no(key)], chosen=None))), 1, "without the yes it is cancelled")
                self.assertEqual(self.cancels(self.plan(self.row(), said=[self.no(key)])), [])

    def test_a_yes_pressed_while_the_no_was_carried_out_puts_the_ticket_back(self):
        for key in (f"plane/{ITEM}", OLD_KEY):
            with self.subTest(key=key):
                self.setUp()
                plan = self.plan(closed=self.closed(), said=[self.no(key)])
                (chose,) = [a for a in plan["actions"] if a["type"] == "choice"]
                actor = act.Actor(self.cfg, None, self.gh, "main")
                with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                    actor.choice(chose)
                (update,) = actor.ticket_updates["plane"]
                self.assertEqual((update["item"], update["intake"], update["state"]), (f"ref:{REF}", "accept", "group:backlog"))
                # The next round knows the yes by the item's number and by its first key, and leaves it open.
                (written,) = [part for e in self.gh.log if e[0] == "comment" for part in e if isinstance(part, str) and part.startswith("<!-- agent-choice")]
                self.assertEqual(self.cancels(self.plan(self.row(), said=[self.no(key)], chosen=None, written=written)), [])

    def test_a_yes_written_down_and_not_yet_answered_puts_it_back_too(self):
        written = choices.comment(CHOICE, "accept", REF, 0, fx.TICK_RUN, None, None, "Accepted.", key=OLD_KEY)
        plan = self.plan(closed=self.closed(), said=[self.no(OLD_KEY)], written=written)
        self.assertEqual([u["state"] for u in plan["plane_updates"] if u.get("intake") == "accept"], ["group:backlog"])

    def test_a_yes_takes_back_nothing_but_the_leads_no(self):
        for closed, said, why in ((self.closed("completed"), [self.no(OLD_KEY)], "done since"), (self.closed(), [], "someone else cancelled it"),
                                  (self.closed(), [self.no(OLD_KEY, "accept")], "the lead had said yes")):
            with self.subTest(why=why):
                plan = self.plan(closed=closed, said=said)
                self.assertEqual([a for a in plan["actions"] if a["type"] == "choice"], [])
                self.assertEqual([(o["state"], o["line"]) for o in plan["choice_outcomes"]], [("refused", choices.LINES["closed"])], "and the card says so")

    def test_an_open_ticket_keeps_its_state(self):
        (chose,) = [a for a in self.plan(self.row())["actions"] if a["type"] == "choice"]
        self.assertNotIn("back", chose)
        actor = act.Actor(self.cfg, None, self.gh, "main")
        actor.choice(chose)
        self.assertEqual(actor.ticket_updates["plane"][0]["state"], "")


if __name__ == "__main__":
    sys.exit(unittest.main())
