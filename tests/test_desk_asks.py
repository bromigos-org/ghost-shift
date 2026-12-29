"""An ask in a transcript chunk handed straight to the desk is filed once
(desk/livecall.py, desk/deskd.py `Desk.ticket`; docs/desk.md, "Heard in the
call"). ticket 2357, as VECTOR narrowed it: one explicit ask files one ask,
and the same chunk again files no duplicate.

The chunk goes in where the desk takes every line of the call
(`desk.live.hear`, as deskd does for a caption or a chat line). The lab's
model and the account broker are tests/test_live_call.py's stand-ins: the
model answers the way the gateway does, and the broker answers the session
ticket route as the real one does (broker/desktickets.py). The desk's brain
is played by the test: for each turn that offers an item, it does what the
turn asks, the `ticket` tool with that item's identity. Fixtures only."""

from __future__ import annotations

import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_ghost_tickets as tg  # noqa: E402
import test_live_call as tl  # noqa: E402
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

deskd = tl.deskd

# One explicit ask, said outright by one of the company's people, with its owner.
CHUNK = ("Sam", "Nick will call the accountant on Friday.")


class AskFromAChunk(tl.Case):
    def hand_in(self, who, text, source="chat"):
        """The chunk to the desk, then its clock for a while (a pass, the ask's hold)."""
        self.desk.live.hear(who, text, source)
        for _ in range(HOLD_TICKS):
            self.clock.at += 1
            self.tick()

    def brain(self):
        """The brain's part: each offered item becomes one `ticket` call, as the turn asks."""
        filed = []
        for turn in self.live.take_turns():
            identity = re.search(r"item (live/[0-9.]+/[0-9]+)\)", turn).group(1)
            answer = self.desk.handle("ticket", {"ticket": tg.proposal("Call the accountant on Friday"), "item": identity})
            self.assertTrue(answer.get("ok"), answer)
            filed.append(identity)
        return filed

    def test_one_explicit_ask_files_one_ask(self):
        with mock.patch.object(deskd, "broker_call", side_effect=self.broker):
            self.hand_in(*CHUNK)
            filed = self.brain()
        self.assertEqual(filed, ["live/7100001.1/1"])
        self.assertEqual(len(self.broker.tickets), 1, "one ask, one ticket")
        self.assertEqual(len(self.extractor.items), 1)
        self.assertEqual(self.extractor.items[1]["state"], "recorded")

    def test_the_same_chunk_again_files_no_duplicate(self):
        with mock.patch.object(deskd, "broker_call", side_effect=self.broker):
            self.hand_in(*CHUNK)
            first = self.brain()
            # The same chunk handed in again, after the ask was filed.
            self.hand_in(*CHUNK)
            again = self.brain()
        self.assertEqual(first, ["live/7100001.1/1"])
        self.assertEqual(again, [], "the repeat is the same item: nothing more is offered")
        self.assertEqual(len(self.transcript.lines), 2, "both chunks were heard")
        self.assertEqual(len(self.extractor.items), 1, "one item for both")
        self.assertEqual(len(self.broker.tickets), 1, "never filed twice")

    def test_the_same_chunk_twice_before_a_pass_files_one_ask(self):
        with mock.patch.object(deskd, "broker_call", side_effect=self.broker):
            self.desk.live.hear(*CHUNK, "chat")
            self.hand_in(*CHUNK)
            filed = self.brain()
        self.assertEqual(len(self.transcript.lines), 2)
        self.assertEqual(filed, ["live/7100001.1/1"])
        self.assertEqual(len(self.broker.tickets), 1)


# Long enough for a pass (PAUSE_SECONDS after the chunk) and the hold after it.
HOLD_TICKS = tl.livecall.HOLD_SECONDS + tl.livecall.PAUSE_SECONDS + 5


if __name__ == "__main__":
    unittest.main()
