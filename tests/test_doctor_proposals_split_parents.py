"""The shift doctor's "proposals wait for a ready label" count holds only
proposals (control#6953).

Traced on 2026-12-27: the open `agent-filed` issues without a ready label
that were newest in agents (#6889, #6900, #6920 among them) were split
parents. The size check had split each into parts, or its run had handed it
to another repository, and each waits on its parts. The feed marks them
`not_yet` and leaves them out of its own count of proposals (agentlib/feed.py
`proposed`, its `lanes`). They are in the state table's `ticket:split`, owned
by the system with its own timeout (agentlib/statetable.py), and the doctor's
`held_too_long` holds them to that timeout. Neither VECTOR's triage nor the
keeper reads them (agentlib/keepplan.py `keep_cards` holds every split back),
so they never get a ready label and are not in `issue:proposal`. But
`work_flowing` counted every entry in the feed's proposal list, so each
split parent counted against FLOW_PROPOSED_MAX as a proposal nobody
decided. No FLOW_ line moves here.

The feed is built by the real planner and feed code from the fake GitHub of
test_status.py, with a real Split ledger line, so the `not_yet` mark and the
lane count come from the code that makes them, not from a hand-made dict.
"""

import unittest

import fake_github as fx  # noqa: F401  (sets up the import path)

import test_sizecheck as ts
import test_status as tstatus
from agentlib import doctor


def split_feed():
    """The real feed: app#40 split by the size check (a split parent), web#41 a proposal waiting for a yes."""
    gh = tstatus.proposals()
    gh.state_issue("Split", 11, [ts.split_line(f"size/app/40/{ts.EPOCH}")])
    return tstatus.built(gh)


class SplitParentsAreNotProposals(unittest.TestCase):
    def test_the_real_feed_marks_the_split_parent(self):
        """What the doctor reads: the split parent is in the list, marked `not_yet`, and out of the feed's own count."""
        built = split_feed()
        entry = tstatus.one(built["proposed"], "app", 40)
        self.assertIs(entry["not_yet"], True)
        self.assertEqual(next(lane for lane in built["lanes"] if lane["id"] == "proposed")["count"], 1)

    def test_a_split_parent_is_not_counted_as_a_proposal(self):
        numbers = doctor.work_flowing(split_feed())
        self.assertEqual(numbers["backlog"]["proposed"], 1, "only web#41 waits for a ready label; app#40 waits on its parts")

    def test_split_parents_do_not_carry_the_count_over_the_ceiling(self):
        """FLOW_PROPOSED_MAX proposals and one split parent: within the line, nothing filed."""
        built = split_feed()
        real = tstatus.one(built["proposed"], "web", 41)
        parent = tstatus.one(built["proposed"], "app", 40)
        # The feed lists at most 30 and counts the rest (feed.py MAX_PROPOSED, `omitted`); its lane count covers them all.
        built["proposed"] = [real] * 30 + [parent]
        built["omitted"] = {**built.get("omitted", {}), "proposed": doctor.FLOW_PROPOSED_MAX - 30}
        for lane in built["lanes"]:
            if lane["id"] == "proposed":
                lane["count"] = doctor.FLOW_PROPOSED_MAX
        numbers = doctor.work_flowing(built)
        self.assertEqual(numbers["backlog"]["proposed"], doctor.FLOW_PROPOSED_MAX)
        found = doctor.check_work_flowing({"taken_at": "2026-12-27T08:00:00Z", "control_repo": "agents", "work_flow": numbers})
        self.assertNotIn("work_flowing:proposed", {f.key for f in found})

    def test_without_a_lane_count_the_listed_split_parents_are_left_out(self):
        """An older feed with no `lanes`: the split parents it lists are still not proposals."""
        built = split_feed()
        built.pop("lanes")
        built["omitted"] = {**built.get("omitted", {}), "proposed": 4}
        self.assertEqual(doctor.work_flowing(built)["backlog"]["proposed"], 1 + 4)

    def test_a_real_proposal_over_the_ceiling_still_files(self):
        built = split_feed()
        for lane in built["lanes"]:
            if lane["id"] == "proposed":
                lane["count"] = doctor.FLOW_PROPOSED_MAX + 1
        numbers = doctor.work_flowing(built)
        found = {f.key for f in doctor.check_work_flowing({"taken_at": "2026-12-27T08:00:00Z", "control_repo": "agents", "work_flow": numbers})}
        self.assertIn("work_flowing:proposed", found)


if __name__ == "__main__":
    unittest.main()
