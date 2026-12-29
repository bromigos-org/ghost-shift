"""The status feeds the ticks left survive a restart of the broker (2026-12-15
01:54Z: the broker restarted, the bromigos tick left no feed, and VECTOR's bridge
read `businesses=0` from the mirror). With a state directory each business's
newest feed is kept in one file there and read back on start."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402

FEED = '{"schema":1,"generated_at":"2026-12-15T01:43:00Z","headline":"2 working"}'


class FeedRestart(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_a_feed_kept_is_there_after_a_restart(self):
        first = broker.Feeds(min_interval=0)
        self.assertEqual(first.keep_on_disk(self.dir.name, 1000.0), 0)
        self.assertIsNone(first.store("bromigos", broker.parse_feed(FEED.encode()), 1000.0))
        again = broker.Feeds(min_interval=0)
        self.assertEqual(json.loads(again.document())["feeds"], [])
        self.assertEqual(again.keep_on_disk(self.dir.name, 1060.0), 1)
        (entry,) = json.loads(again.document())["feeds"]
        self.assertEqual((entry["business"], entry["feed"]["headline"]), ("bromigos", "2 working"))
        self.assertEqual(again.latest("bromigos")[0], 1000.0, "when it came, not when it was read back")
        self.assertEqual(sorted(os.listdir(self.dir.name)), ["status-feed-bromigos.json"], "no temporary file left")

    def test_a_feed_too_old_or_out_of_shape_is_not_read_back(self):
        old = broker.Feeds(min_interval=0)
        old.keep_on_disk(self.dir.name, 0.0)
        old.store("bromigos", broker.parse_feed(FEED.encode()), 0.0)
        with open(os.path.join(self.dir.name, "status-feed-northwind.json"), "w", encoding="utf-8") as handle:
            json.dump({"at": 100.0, "text": "not a feed"}, handle)
        with open(os.path.join(self.dir.name, "status-feed-Bad Name.json"), "w", encoding="utf-8") as handle:
            json.dump({"at": 100.0, "text": FEED}, handle)
        later = broker.Feeds(min_interval=0)
        self.assertEqual(later.keep_on_disk(self.dir.name, broker.FEED_RELOAD_MAX_AGE_SECONDS + 1.0), 0)
        self.assertEqual(json.loads(later.document())["feeds"], [])

    def test_without_a_state_directory_it_is_memory_alone(self):
        feeds = broker.Feeds(min_interval=0)
        feeds.store("bromigos", broker.parse_feed(FEED.encode()), 1000.0)
        self.assertEqual(os.listdir(self.dir.name), [])
        self.assertEqual(len(json.loads(feeds.document())["feeds"]), 1)


if __name__ == "__main__":
    unittest.main()
