"""The broker's memory of the lead's request ids (MAX_LEAD_SEEN, raised to
50,000 on 2026-12-20 after 5,000 filled and every new request was refused):
it still refuses at its most, and tells the tick how full it is (`queue`:
`seen`, `seen_most`) for the shift doctor's `lead_seen`."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import broker  # noqa: E402


def request_id(n):
    return f"{n:032x}"


class LeadSeen(unittest.TestCase):
    def test_full_at_its_most_and_counted_for_the_tick(self):
        queue = broker.LeadQueue()
        with mock.patch.object(broker, "MAX_LEAD_SEEN", 3), mock.patch.object(broker, "MAX_LEAD_PENDING", 100):
            for n in range(3):
                self.assertEqual(queue.add("example", request_id(n), "{}", 1000.0 + n), "queued")
            self.assertEqual(queue.add("example", request_id(9), "{}", 1010.0), "ids_full", "at its most a new request is refused")
            self.assertEqual(queue.add("example", request_id(0), "{}", 1011.0), "known", "one sent twice is taken once")
            served = json.loads(queue.pending("example", 1012.0))
        self.assertEqual((served["queue"]["seen"], served["queue"]["seen_most"]), (3, 3))

    def test_the_most_is_fifty_thousand(self):
        self.assertEqual(broker.MAX_LEAD_SEEN, 50000)


if __name__ == "__main__":
    unittest.main()
