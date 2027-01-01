"""An update's `labels` (P4b, 3c-5): a handoff record's labels by name.

`trackers.update` writes `handoff` and one `stop:<reason>` (planeitem.py
`handoff_labels`), nothing else; the broker adds them (broker.py
`_add_labels`) once its items say `add_labels: true`."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import planeitem, trackers  # noqa: E402


class UpdateLabels(unittest.TestCase):
    def update(self, labels):
        return trackers.update("item-1", "PROJ", "handoff/" + "a" * 16, "Handoff record", labels=labels)

    def test_the_handoff_labels_go_by_name(self):
        for stop in planeitem.STOP_REASONS:
            self.assertEqual(self.update(planeitem.handoff_labels(stop))["labels"], ["handoff", f"stop:{stop}"])

    def test_anything_else_is_left_out(self):
        self.assertNotIn("labels", self.update(()))
        self.assertNotIn("labels", self.update(["ghost-ready"]))
        self.assertNotIn("labels", self.update(["stop:ci", "stop:quota"]), "one stop at a time")
        self.assertEqual(self.update(["handoff", "ghost-ready"])["labels"], ["handoff"])

    def test_the_pattern_is_the_brokers(self):
        import re
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "broker", "broker.py"), encoding="utf-8") as handle:
            source = handle.read()
        found = re.search(r"^STOP_REASONS = \(([^)]*)\)", source, re.M)
        self.assertEqual(tuple(re.findall(r'"([^"]+)"', found.group(1))), planeitem.STOP_REASONS)
        for stop in planeitem.STOP_REASONS:
            self.assertTrue(trackers.HANDOFF_LABEL_RE.fullmatch(f"stop:{stop}"))
        self.assertFalse(trackers.HANDOFF_LABEL_RE.fullmatch("stop:other"))


if __name__ == "__main__":
    unittest.main()
