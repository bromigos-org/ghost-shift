"""The shift doctor's proposal ceiling (ticket 5138, control#5449): the lead
decided to raise FLOW_PROPOSED_MAX so the 108 proposals the doctor found
waiting on 2026-12-23 sit within the line, and no other FLOW_ line moved."""

import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor

TAKEN = "2026-12-23T08:00:00Z"


def numbers(proposed):
    # The finding's own numbers, with only the proposal count varied.
    return {"started_per_hour": 14.36, "merged_per_day": 15.43, "starts_per_merge": 22.3, "rejected_7d": 1365,
            "backlog": {"proposed": proposed, "for_lead": 40, "waiting": 92, "needs_person": 7, "working": 25},
            "worked_on_7d": 0, "fully_done_7d": 0}


def keys(proposed):
    return {f.key for f in doctor.check_work_flowing({"taken_at": TAKEN, "control_repo": "agents", "work_flow": numbers(proposed)})}


class ProposedCeiling(unittest.TestCase):
    def test_the_ceiling_is_above_the_108_found(self):
        self.assertGreater(doctor.FLOW_PROPOSED_MAX, 108)

    def test_108_waiting_proposals_are_within_the_line(self):
        self.assertNotIn("work_flowing:proposed", keys(108))
        # The other line that held in that run still files: only the proposal line was raised.
        self.assertIn("work_flowing:starts", keys(108))

    def test_past_the_ceiling_it_still_files(self):
        self.assertNotIn("work_flowing:proposed", keys(doctor.FLOW_PROPOSED_MAX))
        self.assertIn("work_flowing:proposed", keys(doctor.FLOW_PROPOSED_MAX + 1))

    def test_no_other_line_moved(self):
        self.assertEqual((doctor.FLOW_MERGED_PER_DAY_MIN, doctor.FLOW_STARTS_PER_MERGE_MAX, doctor.FLOW_NEEDS_PERSON_MAX,
                          doctor.FLOW_LIVE_MIN_WORKED), (5.0, 8.0, 10, 20))


if __name__ == "__main__":
    unittest.main()
