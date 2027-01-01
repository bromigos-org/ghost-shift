"""The shift doctor's `store_answer_size` check (control#2870): a read of the
session store near or past what the account broker relays (1 MB) is one
ticket a day on the lead's lane, before it stops a reader as the runs read
did on 2026-12-12."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, schedules  # noqa: E402

GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-16T20:30:00Z"}
LIMIT = 1024 * 1024


def lab(*items):
    return {"schema": 1, "results": {}, "store_answers": {"schema": 1, "limit_bytes": LIMIT, "warn_bytes": int(LIMIT * 0.6), "keep_hours": 24,
                                                          "items": [dict(zip(("route", "largest_bytes", "near", "too_large"), item), last_at=None)
                                                                    for item in items]}}


class StoreAnswerSize(unittest.TestCase):
    def test_a_list_the_tick_could_not_read_whole_is_a_ticket_with_or_without_the_lab(self):
        said = ["The tick could not read the ghosts' settled questions from the session store: the answer is over the 256 kB this reader takes. None of them is known this tick."]
        for answers in (None, lab(("/v1/runs/read", 100 * 1024, 0, 0))):
            (found,) = doctor.check_store_answer_size({**GITHUB, "lists_unread": said}, answers)
            self.assertEqual((found.key, found.severity, found.lane, found.evidence), ("store_answer_size:unread", "block", "lead", said))
        self.assertEqual(len(doctor.check_store_answer_size({**GITHUB, "lists_unread": said}, lab(("/v1/ledger/read", 700 * 1024, 3, 0)))), 2)
        self.assertEqual(doctor.check_store_answer_size({**GITHUB, "lists_unread": []}, None), [])

    def test_a_planted_read_near_the_limit_is_one_ticket_for_the_lead(self):
        (found,) = doctor.check_store_answer_size(GITHUB, lab(("/v1/ledger/read", 700 * 1024, 3, 0), ("/v1/runs/read", 100 * 1024, 0, 0)))
        self.assertEqual((found.check, found.action, found.lane, found.repo, found.severity), ("store_answer_size", "ticket", "lead", "example/agents", "slow"))
        self.assertEqual(found.facts, {"day": "2026-12-16", "routes": ["/v1/ledger/read"]}, "only the route near the limit")
        self.assertIn("`/v1/ledger/read`: largest 700 KB (68% of the limit), 3 near it", found.evidence)
        self.assertIn("## Done when", found.ticket_body)

    def test_a_route_is_held_to_its_own_limit(self):
        block = lab(("/v1/plan-answers/read", 2 * LIMIT, 0, 0))
        block["store_answers"]["items"][0]["limit_bytes"] = 4 * LIMIT
        self.assertEqual(doctor.check_store_answer_size(GITHUB, block), [])
        block["store_answers"]["items"][0]["largest_bytes"] = 3 * LIMIT
        (found,) = doctor.check_store_answer_size(GITHUB, block)
        self.assertIn("(75% of the limit)", found.evidence[1])

    def test_a_refused_read_blocks_and_comes_first(self):
        (found,) = doctor.check_store_answer_size(GITHUB, lab(("/v1/ledger/read", 700 * 1024, 1, 0), ("/v1/runs/read", LIMIT + 1, 0, 2)))
        self.assertEqual(found.severity, "block")
        self.assertTrue(found.evidence[1].startswith("`/v1/runs/read`"), found.evidence)
        self.assertIn("2 answer(s) were over it and refused", found.summary)

    def test_reads_well_under_it_and_a_lab_that_says_nothing_are_quiet(self):
        self.assertEqual(doctor.check_store_answer_size(GITHUB, lab(("/v1/ledger/read", 300 * 1024, 0, 0))), [])
        self.assertEqual(doctor.check_store_answer_size(GITHUB, {"schema": 1, "results": {}}), [])
        self.assertEqual(doctor.check_store_answer_size(GITHUB, None), [])
        self.assertEqual(doctor.check_store_answer_size(GITHUB, lab(("not a route", LIMIT, 1, 1))), [], "odd items are left out")

    def test_it_is_registered_reads_the_lab_and_files_in_the_control_repository(self):
        self.assertIn("store_answer_size", [name for name, _ in doctor.CHECKS])
        self.assertIn("store_answer_size", schedules.DOCTOR_CHECKS)
        self.assertIn("store_answer_size", doctor.LAB_CHECKS)
        self.assertIn("store_answer_size", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
