"""Shipped after Merged, in the session store: a session whose
latest state is merged and live (`flow_step` live, the status feed's Shipped
state, scripts/agentlib/feed.py DONE_STATES) is over, and says "Shipped"; one
merged and still on its way (pin, roll-out, publish, check) is open and says
nothing. Needs only the store's own files, no database."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import tracker as K  # noqa: E402


class ShippedLine(unittest.TestCase):
    def test_merged_and_live_is_shipped(self):
        self.assertEqual(K.over({"lane": "done", "phrase": "Merged", "flow_step": "live"}, []), {"how": "live", "line": "Shipped"})

    def test_merged_on_its_way_is_not_shipped(self):
        for step in ("pin", "roll", "publish", "check"):
            self.assertIsNone(K.over({"lane": "done", "phrase": "Merged", "flow_step": step}, [({"group": "completed"}, False)]), step)
        self.assertIsNone(K.over({"lane": "done", "phrase": "Merged"}, [({"group": "completed"}, False)]), "a merge alone")


if __name__ == "__main__":
    unittest.main()
