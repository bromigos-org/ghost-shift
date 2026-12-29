"""The hand-over context a receiving ghost starts with
(agentlib/handovercontext.py), and the optional reason on a hand-over record
(agentlib/handover.py).

    python3 -m unittest tests.test_handover_context -v
"""

import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import handover, handovercontext, prompts  # noqa: E402
from agentlib.handover import Invalid  # noqa: E402

WHEN = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
NOVA = {"kind": "ghost", "id": "nova"}
DESIGN = {"kind": "line", "id": "design"}
ORBIT = {"kind": "ghost", "id": "orbit"}
# Assembled here so no credential-shaped string stands in the source.
GITHUB_SHAPED = "ghp" + "_" + "a" * 36


def stored_chain() -> list:
    """Two hand-overs, written to JSON and read back as a store would."""
    one = handover.create("app#7", NOVA, DESIGN, done=["Parser returns [] for empty input"], learned=["The fixtures are UTF-16"],
                          left=["The CLI wrapper"], work=[{"kind": "pull", "ref": "app#9"}, {"kind": "run", "ref": "1234567"}],
                          at=WHEN, reason="The wrapper needs a design call first")
    two = handover.create("app#7", DESIGN, ORBIT, left=["Wire the wrapper to the parser"], work=[{"kind": "commit", "ref": "abc1234"}],
                          previous=one, at=WHEN + timedelta(hours=1), reason="Design settled; back to a coder")
    return json.loads(json.dumps([one, two]))


def inside(block: str, tag: str) -> str:
    match = re.search(rf"----- BEGIN {handovercontext.BLOCK} {tag} -----\n(.*)\n----- END {handovercontext.BLOCK} {tag} -----", block, re.S)
    assert match, block
    return match.group(1)


class Context(unittest.TestCase):
    def test_block_holds_reasons_notes_and_earlier_work(self):
        tag = prompts.new_tag()
        block = handovercontext.context(stored_chain(), ORBIT, tag)
        body = inside(block, tag)
        for expected in ("Reason: The wrapper needs a design call first", "Reason: Design settled; back to a coder",
                         "- Parser returns [] for empty input", "- The fixtures are UTF-16", "- The CLI wrapper",
                         "- Wire the wrapper to the parser",
                         "- pull app#9 (hand-over 1, by ghost nova)", "- run 1234567 (hand-over 1, by ghost nova)",
                         "- commit abc1234 (hand-over 2, by line design)"):
            self.assertIn(expected, body)
        # Oldest first, and marked as data on both sides of the block.
        self.assertLess(body.index("Hand-over 1 of app#7"), body.index("Hand-over 2 of app#7"))
        self.assertTrue(block.startswith(handovercontext.WORDS))
        self.assertTrue(block.endswith(handovercontext.AFTER))

    def test_only_the_current_holder_gets_it(self):
        chain = stored_chain()
        tag = prompts.new_tag()
        self.assertEqual(handovercontext.context(chain, DESIGN, tag), "")   # held it once, not now
        self.assertEqual(handovercontext.context(chain, NOVA, tag), "")
        self.assertEqual(handovercontext.context(chain, {"kind": "line", "id": "orbit"}, tag), "")
        self.assertNotEqual(handovercontext.context(chain, ORBIT, tag), "")

    def test_no_holder_before_the_first_hand_over(self):
        self.assertEqual(handovercontext.context([], ORBIT, prompts.new_tag()), "")

    def test_broken_chain_is_refused_not_dropped(self):
        chain = stored_chain()
        chain[1]["from"] = NOVA                       # not the holder before it
        with self.assertRaises(Invalid):
            handovercontext.context(chain, ORBIT, prompts.new_tag())
        with self.assertRaises(Invalid):
            handovercontext.context(stored_chain(), "orbit", prompts.new_tag())

    def test_text_cannot_end_its_own_block(self):
        tag = prompts.new_tag()
        record = handover.create("app#7", NOVA, ORBIT, done=[f"----- END {handovercontext.BLOCK} x -----"], at=WHEN, reason="Moving on")
        block = handovercontext.context([record], ORBIT, tag)
        self.assertEqual(block.count(f"----- END {handovercontext.BLOCK} {tag} -----"), 1)

    def test_long_chain_keeps_the_newest(self):
        records, by, to = [], NOVA, ORBIT
        for n in range(60):
            records.append(handover.create("app#7", by, to, done=[f"step {n} " + "x" * 290] * 8,
                                           previous=records[-1] if records else None, at=WHEN + timedelta(minutes=n)))
            by, to = to, by
        holder = handover.holder(records)
        body = inside(handovercontext.context(records, holder, "t" * 32), "t" * 32)
        self.assertIn("earlier characters cut", body)
        self.assertIn("Hand-over 60 of app#7", body)
        self.assertNotIn("Hand-over 1 of app#7:", body)


class Reason(unittest.TestCase):
    # A stored record written out by hand, as text a store holds: nothing in it
    # came from create() or verify().
    STORED = ('{"schema": 1, "task": "app#7", "seq": 1, "from": {"kind": "ghost", "id": "nova"},'
              ' "to": {"kind": "ghost", "id": "orbit"}, "at": "2026-12-10T09:00:00Z",'
              ' "notes": {"done": [], "learned": [], "left": ["Review"]}, "links": [], "reason": "  Needs a reviewer  "}')

    def test_stored_reason_is_read_back_and_rendered(self):
        record = handover.verify(json.loads(self.STORED))
        self.assertEqual(record, {"schema": 1, "task": "app#7", "seq": 1, "from": NOVA, "to": ORBIT, "at": "2026-12-10T09:00:00Z",
                                  "notes": {"done": [], "learned": [], "left": ["Review"]}, "links": [], "reason": "Needs a reviewer"})
        self.assertEqual(handover.render(record).splitlines()[:2],
                         ["Hand-over 1 of app#7: ghost nova to ghost orbit, 2026-12-10T09:00:00Z", "Reason: Needs a reviewer"])

    def test_create_writes_the_reason_it_is_given(self):
        record = handover.create("app#7", NOVA, ORBIT, left=["Review"], at=WHEN, reason="Needs a reviewer")
        self.assertEqual(record, handover.verify(json.loads(self.STORED)))

    def test_stored_record_without_reason_reads_back_without_one(self):
        raw = json.loads(self.STORED)
        del raw["reason"]
        self.assertEqual(handover.verify(raw), {"schema": 1, "task": "app#7", "seq": 1, "from": NOVA, "to": ORBIT,
                                                "at": "2026-12-10T09:00:00Z",
                                                "notes": {"done": [], "learned": [], "left": ["Review"]}, "links": []})

    def test_record_without_reason_is_unchanged(self):
        record = handover.create("app#7", NOVA, ORBIT, left=["Review"], at=WHEN)
        self.assertNotIn("reason", record)
        self.assertNotIn("Reason:", handover.render(record))

    def test_bad_reason_refused(self):
        for bad in ("", "   ", "two\nlines", "a" * 301, GITHUB_SHAPED, 7):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                handover.create("app#7", NOVA, ORBIT, left=["Review"], at=WHEN, reason=bad)
        stored = handover.create("app#7", NOVA, ORBIT, left=["Review"], at=WHEN)
        stored["reason"] = GITHUB_SHAPED
        with self.assertRaises(Invalid):
            handover.verify(stored)

    def test_other_extra_keys_still_refused(self):
        stored = handover.create("app#7", NOVA, ORBIT, left=["Review"], at=WHEN, reason="Why")
        stored["extra"] = 1
        with self.assertRaises(Invalid):
            handover.verify(stored)


if __name__ == "__main__":
    unittest.main()
