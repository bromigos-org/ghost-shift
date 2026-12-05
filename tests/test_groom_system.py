"""The system's own proposals the lead accepted (decided 2026-12-02):
from 27 Nov to 2 Dec the system's improvement jobs started nothing, because an
accept "changed nothing but the label" and grooming skipped the system's own
proposals. Now an accepted proposal that passes the ticket standard is promoted
like any item, with no person's hand-over, within `groom.system_per_day`, its
origin on the item; never a founder's matter or the engine's own guards."""

import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT

from agentlib import groom, triage

import test_groom as tg

KEY = "schedule/retro/1001/1"
SYSTEM = tg.GROOM + "  system_per_day: 1\n"


def accepted(key=KEY, decision="accept", at=None):
    return fx.comment(triage.comment(key, decision, "c" * 32, fx.TICK_RUN, "Small and clear."), user=ACTIONS_BOT, at=at or fx.ago(hours=1))


class Promoted(tg.Planned):
    def setUp(self):
        super().setUp()
        self.gh.state_issue("Triage", 95, [accepted()])

    def test_an_accepted_proposal_is_promoted_with_no_hand_over_and_says_who_proposed_it(self):
        p = self.plan(tg.row(system=True, key=KEY), policy=tg.pol(SYSTEM))
        (action,) = self.filed(p)
        self.assertEqual((action["how"], action["origin"]), ("lead", "the retro"))
        self.assertIn("was proposed by the retro, accepted by VECTOR", action["why"])

    def test_off_declined_or_unknown_it_waits_as_before(self):
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key=KEY))), [], "groom.system_per_day 0: off")
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/2"), policy=tg.pol(SYSTEM))), [], "not accepted")
        self.gh.state_issue("Triage", 96, [accepted("schedule/retro/1001/3", decision="decline")])
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/3"), policy=tg.pol(SYSTEM))), [], "declined")

    def test_founders_matters_and_the_engines_guards_are_refused(self):
        for words in ("A ghost raises the review cap to twelve and fixes the parser", "A ghost edits policy.yml and fixes the parser",
                      "A ghost changes what customers pay and fixes the parser", "A ghost moves the sign-in page and fixes the parser"):
            html = tg.GOOD.replace("A ghost fixes the parser", words)
            self.assertEqual(self.filed(self.plan(tg.row(system=True, key=KEY, description_html=html), policy=tg.pol(SYSTEM))), [], words)
        self.assertEqual(groom.system_guard("Fix the parser", "A ghost fixes the parser."), "")
        self.assertIn("guards", groom.system_guard("Lower the broker's caps", "The account broker gets a new per_day."))

    def test_the_days_allowance_is_a_notice_not_a_silent_stop(self):
        self.gh.state_issue("Triage", 97, [accepted("schedule/retro/1001/2")])
        p = self.plan(tg.row(21, system=True, key=KEY), tg.row(22, system=True, key="schedule/retro/1001/2"), policy=tg.pol(SYSTEM))
        self.assertEqual(len(self.filed(p)), 1, "one a day here")
        self.assertTrue(any(w.startswith("must see:") and "groom.system_per_day" in w for w in p["warnings"]))
        (notice,) = p["notices"]
        self.assertEqual((notice["kind"], len(notice["date"])), ("system_proposals", 10))
        from agentlib import sessions
        ctx = sessions.Context.__new__(sessions.Context)
        ctx.tenant = "bromigos"
        (event,) = sessions.notice_events(ctx, p["notices"])
        self.assertEqual((event["type"], event["session"]["anchor"], event["source"]["key"]),
                         ("keeper.notice", "keeper:cards", f"keeper/notice/system_proposals/{notice['date']}"))


# Only its own tests: the inherited ones run in test_groom.py.
for _name in [n for n in dir(tg.Planned) if n.startswith("test_")]:
    if _name not in vars(Promoted):
        setattr(Promoted, _name, None)


if __name__ == "__main__":
    unittest.main()
