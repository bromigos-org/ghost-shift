"""A ticket the system filed by itself with no "Done when", or a blank one,
is proposed under its `*.no-done-when` rule even where nothing lets it start:
no policy.yml at all, or a policy that does not list its provenance in
`start_alone.provenance` (control#5537, ticket 4828; the review of control#2265).

Before, those branches returned the generic `ghost.proposed` or
`schedule.proposed` ahead of the clarity check, so the card never said the
ticket also lacked what would let it start once the policy allowed it.

Each case runs a real tick (planner.build_plan) on test_ghost_tickets.py's
`Starting` fixtures, as test_ghost_start_done_when.py does, and asks the
tick's own start decision again with only the policy and the ticket's
"Done when" changed.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402,F401  (sets sys.path for agentlib)
import test_ghost_start_done_when as dw  # noqa: E402
import test_ghost_tickets as gt  # noqa: E402
from agentlib import policy as policies  # noqa: E402

UNLISTED = gt.POLICY.replace("provenance: [owner_verified, ghost_filed]", "provenance: [owner_verified]")


class NoPolicy(unittest.TestCase):
    setUp_planning, reviews, filed = gt.Planning.setUp, gt.Planning.reviews, gt.Planning.filed
    setUp, plan, small = gt.Starting.setUp, gt.Starting.plan, gt.Starting.small
    tick = dw.Intake.tick

    def decide(self, asked, item, policy, starts_today=None, **over):
        me, args, kwargs, _result = asked[0]
        args = list(args)
        args[0], args[5] = item, policy
        if starts_today is not None:
            args[7] = starts_today
        return me.ghost_start_decision(*args, **dict(kwargs, **over))

    def test_no_policy_and_no_done_when_shows_the_clarity_rule(self):
        _filed, asked = self.tick()
        item = asked[0][1][0]
        for name, blank in dw.BLANKS.items():
            with self.subTest(name):
                bare = dw.without_done_when(item, blank)
                self.assertEqual(self.decide(asked, bare, None), ("propose", "ghost.no-done-when"))
                self.assertEqual(self.decide(asked, bare, None, scheduled=True, family="schedule"), ("propose", "schedule.no-done-when"))
                self.assertEqual(self.decide(asked, bare, None, family="split"), ("propose", "split.no-done-when"))

    def test_no_policy_with_a_done_when_keeps_the_generic_rule(self):
        _filed, asked = self.tick()
        item = asked[0][1][0]
        self.assertEqual(self.decide(asked, item, None), ("propose", "ghost.proposed"))
        self.assertEqual(self.decide(asked, item, None, scheduled=True, family="schedule"), ("propose", "schedule.proposed"))

    def test_a_policy_that_does_not_list_the_provenance_shows_the_clarity_rule(self):
        _filed, asked = self.tick()
        item = asked[0][1][0]
        unlisted = policies.parse(UNLISTED)
        # The tick's own policy, which lists ghost_filed, starts this very
        # ticket: taking ghost_filed out is what turns it into a proposal.
        self.assertEqual(self.decide(asked, item, asked[0][1][5]), ("start", "start_alone.fix"))
        self.assertEqual(self.decide(asked, item, unlisted), ("propose", "ghost.proposed"))
        self.assertEqual(self.decide(asked, item, unlisted, scheduled=True, family="schedule"), ("propose", "schedule.proposed"))
        for name, blank in dw.BLANKS.items():
            with self.subTest(name):
                bare = dw.without_done_when(item, blank)
                self.assertEqual(self.decide(asked, bare, unlisted), ("propose", "ghost.no-done-when"))
                self.assertEqual(self.decide(asked, bare, unlisted, scheduled=True, family="schedule"), ("propose", "schedule.no-done-when"))

    def test_a_held_cap_still_wins_so_the_proposal_is_decided_again(self):
        """A cap's rule is in HELD_RULES and decided again later; the clarity
        check then runs. It is not replaced here."""
        _filed, asked = self.tick()
        item = dw.without_done_when(asked[0][1][0], "")
        policy = asked[0][1][5]
        self.assertEqual(self.decide(asked, item, policy, starts_today=10 ** 6), ("propose", "ghost.starts_per_day"))

    def test_a_ticket_with_no_done_when_filed_on_a_tick_with_no_policy(self):
        """The whole tick, with no policy.yml: the filed proposal carries the clarity rule."""
        request = gt.request_line(gt.items(dict(self.small(), acceptance="-")))
        self.reviews(request)
        self.policy = None
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.filed(self.plan())], [("propose", "ghost.no-done-when")])


if __name__ == "__main__":
    unittest.main()
