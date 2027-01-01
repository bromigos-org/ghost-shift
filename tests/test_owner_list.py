"""The owner's Needs you holds only what is his (the owner, 2026-11-30 and
2026-12-09; docs/shift-doctor.md, `owner_list`).

On 2026-12-14 one company's Needs you held 94 cards: 90 security rotate cards
he had declined on 2026-12-07 (their findings already in the Security
accepted ledger, the lead re-reading each as his for a week), and project
keeper items labelled `needs-owner` that policy.yml makes the coordinator's.
Nothing counted them. The tick now counts the owner's cards and those that
are not his (agentlib/keepplan.py `owner_list`), the status feed carries it,
and the shift doctor files one ticket a day on the coordinator's lane when
the list is past its limit with cards that are not his.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, keepplan, schedroute, schedules  # noqa: E402
from agentlib import policy as policies  # noqa: E402

# A made-up policy.yml with triage (business-neutral: never this business's own file).
POLICY = """
lead:
  owner: alice
  review_by: "2099-01-01"
start_alone:
  kinds: [fix, test, docs]
  provenance: [owner_verified]
always_ask:
  kinds: [release]
never:
  kinds: [money]
triage:
  roles:
    coordinator:
      kinds: [release]
  lead:
    enabled: true
"""


def card(ref, title, key=None, lane_now="needs_you", text="", kind=""):
    out = {"card": ref, "source": "plane", "title": title, "text": text, "kind": kind, "labels": ["needs-owner"], "lane_now": lane_now,
           "why": [], "intake": False}
    if key:
        out["key"] = key
    return out


class Keeper(keepplan.KeepCards):
    def __init__(self, cards, accepted=()):
        self.cards = cards
        self.ghost_policy = {"policy": policies.parse(POLICY)}
        self.lead = None
        self.security_accepted_lines = [{"key": key} for key in accepted]

    def keep_cards(self):
        return self.cards


class OwnerList(unittest.TestCase):
    def test_a_declined_rotate_card_and_a_card_with_no_reserved_reason_are_not_his(self):
        cards = [
            card("ticket 2290", "Rotate the stripe-access-token credential found in agents", key="security/6d01b2f3fbb5cb38",
                 text="A credential matched the rule stripe-access-token."),
            card("ticket 1176", "Rotate the gcp-api-key credential found in lab-infra", key="security/0226bd218436f6aa"),
            card("ticket 2631", "Verify world keeper can file after the rate limit resets", text="Check whether world keeper can publish its digest again."),
            card("ticket 1031", "Price GPU time at cost x1.5 or more, with a public rate card", text="Set the pricing for GPU time."),
            card("ticket 9", "Coordinator's own", lane_now="coordinator"),
        ]
        found = Keeper(cards, accepted=["security/6d01b2f3fbb5cb38"]).owner_list()
        self.assertEqual(found["count"], 4, "the coordinator's lane is not the owner's list")
        names = {c["card"]: c["why"] for c in found["not_owners"]}
        self.assertEqual(set(names), {"ticket 2290", "ticket 2631"})
        self.assertIn("declined rotating", names["ticket 2290"])
        self.assertEqual(found["not_owners_count"], 2)
        # A rotate card whose finding is not accepted yet, and pricing, stay his.
        self.assertNotIn("ticket 1176", names)
        self.assertNotIn("ticket 1031", names)

    def test_it_names_at_most_the_cap_and_counts_all(self):
        cards = [card(f"BROMI-{n}", f"Verify item {n} matches what shipped") for n in range(1, 41)]
        found = Keeper(cards).owner_list()
        self.assertEqual((found["count"], found["not_owners_count"], len(found["not_owners"])), (40, 40, keepplan.MAX_NOT_OWNERS))


class DoctorCheck(unittest.TestCase):
    def github(self, owner_list):
        return {"taken_at": "2026-12-14T09:00:00Z", "control_repo": "agents",
                "schedule_filing": {"tracker": "plane", "issues": [], "report_work": None, "owner_list": owner_list}}

    def test_past_the_limit_with_cards_that_are_not_his_is_one_ticket_for_the_coordinator(self):
        listed = [{"card": f"BROMI-{n}", "title": f"Rotate the key {n}", "why": "its finding was accepted as it is"} for n in range(25)]
        [f] = doctor.check_owner_list(self.github({"count": 94, "not_owners_count": 90, "not_owners": listed}))
        self.assertEqual((f.check, f.lane, f.action, f.repo), ("owner_list", "coordinator", "ticket", "agents"))
        self.assertIn("94 cards", f.summary)
        self.assertIn("90 of them are not his", f.summary)
        self.assertIn(f"and {90 - doctor.OWNER_LIST_NAMED} more", f.summary)
        self.assertEqual(f.facts, {"day": "2026-12-14"}, "one ticket a day, not one an hour")
        for words in ("closed as done with the evidence", "closed as not needed with the reason", "Never by asking him"):
            self.assertIn(words, f.ticket_body)

    def test_quiet_under_the_limit_or_when_every_card_is_his(self):
        self.assertEqual(doctor.check_owner_list(self.github({"count": doctor.OWNER_LIST_MAX, "not_owners_count": 5, "not_owners": []})), [])
        self.assertEqual(doctor.check_owner_list(self.github({"count": 60, "not_owners_count": 0, "not_owners": []})), [])
        self.assertEqual(doctor.check_owner_list(self.github(None)), [])
        self.assertEqual(doctor.check_owner_list({"taken_at": "2026-12-14T09:00:00Z", "schedule_filing": {"tracker": ""}}), [])

    def test_it_never_lands_on_the_owners_lane(self):
        [f] = doctor.check_owner_list(self.github({"count": 40, "not_owners_count": 3,
                                                    "not_owners": [{"card": "ticket 1", "title": "x", "why": "y"}]}))
        _where, labels = schedroute.route(f.repo, f.ticket_body, "agents", lane=f.lane)
        self.assertFalse({"needs-owner", "needs-founder"} & set(labels))

    def test_the_check_is_registered(self):
        self.assertIn("owner_list", [name for name, _check in doctor.CHECKS])
        self.assertIn("owner_list", schedules.DOCTOR_CHECKS)
        self.assertIn("owner_list", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
