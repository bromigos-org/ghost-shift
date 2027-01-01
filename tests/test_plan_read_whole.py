"""What a tick tells the Lead, the trackers and VECTOR is read from the plan, however long that is (scripts/lead_tick.py,
scripts/tickets_tick.py). On 2026-12-23 the plan grew past the 8 MiB they read of it: a cut file is no JSON, and nothing was told.
No network.
"""

import json
import os
import tempfile
import unittest

import lead_tick
import tickets_tick


class PlanReadWhole(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "plan.json")

    def test_a_plan_longer_than_8_mib_is_read_to_its_end(self):
        plan = {"plane_updates": ["x" * 1024] * (9 * 1024), "last": "told"}
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(plan, handle)
        self.assertGreater(os.path.getsize(self.path), 9 * 1024 * 1024)
        for tick in (lead_tick, tickets_tick):
            with self.subTest(tick.__name__):
                self.assertEqual(tick._read(self.path), plan)

    def test_a_cut_plan_is_still_said_to_be_one(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write('{"plane_updates": [')
        for tick in (lead_tick, tickets_tick):
            with self.subTest(tick.__name__), self.assertRaisesRegex(tick.NotDone, "plan.json is not JSON"):
                tick._read(self.path)


if __name__ == "__main__":
    unittest.main()
