"""docs/meetings.md, "Carried into the next brief": the "No evidence" line
names the tracker snapshot's window for closed items, the broker's own
(broker/broker.py `SNAPSHOT_CLOSED_DAYS`, `MAX_SNAPSHOT_CLOSED`), and says an
older completion falls outside it (control#5544)."""

import random
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from agentlib import trackerread  # noqa: E402


def _constant(name: str) -> int:
    text = (ROOT / "broker" / "broker.py").read_text(encoding="utf-8")
    found = re.search(rf"^{name}\s*=\s*([0-9_]+)\b", text, re.M)
    if found is None:
        raise AssertionError(f"broker/broker.py has no {name}")
    return int(found.group(1).replace("_", ""))


def _no_evidence_line() -> str:
    for line in (ROOT / "docs" / "meetings.md").read_text(encoding="utf-8").splitlines():
        if line.startswith('- **"No evidence" is never "done".**'):
            return line
    raise AssertionError('docs/meetings.md has no "No evidence" line')


class SnapshotWindowDoc(unittest.TestCase):
    def test_names_the_brokers_window(self):
        line = _no_evidence_line()
        self.assertIn(f"closed in the last {_constant('SNAPSHOT_CLOSED_DAYS')} days", line)
        self.assertIn(f"at most {_constant('MAX_SNAPSHOT_CLOSED')}", line)

    def test_says_older_completions_fall_outside(self):
        line = _no_evidence_line()
        self.assertIn("older completions can fall outside the snapshot window", line)
        self.assertNotIn("The snapshot holds open items, so a finished item is missing from it", line)

    def test_says_packing_drops_closed_items_first(self):
        line = _no_evidence_line()
        self.assertIn("closed items are dropped before open ones (`trackerread.pack`", line)

    def test_pack_drops_closed_items_before_open_ones(self):
        # What the line above claims, run on `trackerread.pack` itself: a
        # snapshot too large for the limit loses closed items (counted in
        # `closed_more`) while every open item is still listed.
        rng = random.Random(5544)

        def item(n: int) -> dict:
            return {"ref": f"BROMI-{n}", "title": "%040x" % rng.getrandbits(160)}

        def snapshot(closed: int) -> dict:
            # Shaped the way `trackerread.fetch` builds it: the broker's answer
            # (broker.py PlaneDesk.snapshot) through `shape`, then wrapped.
            answer = {"schema": 1, "kind": "plane", "projects": [{
                "identifier": "BROMI", "items": [item(n) for n in range(40)],
                "closed": [item(1000 + n) for n in range(closed)]}]}
            shaped = trackerread.shape(answer)
            self.assertIsNotNone(shaped)
            return {"schema": 1, "trackers": [shaped], "could_not_fetch": []}

        open_only = len(trackerread.pack(snapshot(0), limit=10**7))
        rng.seed(5544)
        text = trackerread.pack(snapshot(80), limit=open_only + 300)
        self.assertTrue(text)
        project = trackerread.unpack(text)["trackers"][0]["projects"][0]
        self.assertEqual(len(project["items"]), 40)
        self.assertEqual(project["more"], 0)
        self.assertLess(len(project["closed"]), 80)
        self.assertEqual(project["closed_more"], 80 - len(project["closed"]))


if __name__ == "__main__":
    unittest.main()
