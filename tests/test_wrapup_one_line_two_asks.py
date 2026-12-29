"""Two complaints said on one line of a call's record, only one of them
eligible for a proposal (agentlib/wrapup.py `render`, `carry`): the digest and the block the next brief carries mark only
the complaint that was proposed, never its neighbour on the same line.
The line is shared by both asks, so it cannot be the status identity;
the proposal's key on the ask itself (`PROPOSED_AS`, set by
`tracker_entries`) is. Synthetic record and canned answers only."""

from __future__ import annotations

import unittest

import test_wrapup as tw
from agentlib import wrapup

# Line 3 holds two complaints: one the tracker may take, and one outward
# (the founders' own: `tracker_entries` never proposes it).
RECORD_TEXT = "\n".join([
    "Founder A: Morning, everyone.",
    "Founder B: Let's go through what broke this week.",
    "Founder A: The nightly export keeps failing silently, and someone should email the supplier about the late invoices.",
    "Founder B: Agreed, that's all for today.",
])
RECORD = {"date": "2026-11-29", "title": "Founders call", "ref": "ABC-40", "url": "https://tracker.example/doc/1", "updated_at": "",
          "text": RECORD_TEXT, "truncated": False, "kind": "linear", "founders": ["Founder A", "Founder B"]}
ELIGIBLE = "Watch the nightly export for silent failures"
OUTWARD = "Email the supplier about the late invoices"
ANSWER = tw.answer([
    tw.item("automation", "The nightly export keeps failing silently", 3, title=ELIGIBLE, automation="monitor", speaker="Founder A"),
    tw.item("action", "someone should email the supplier about the late invoices", 3, title=OUTWARD, outward=True, speaker="Founder A"),
])


def replay():
    """The wrap-up's file step, as scripts/schedule.py runs it."""
    built = wrapup.build(ANSWER, RECORD_TEXT, set())
    entries = wrapup.tracker_entries(RECORD, built, 5, company="Acme")
    return built, entries, wrapup.render(RECORD, built, entries), wrapup.carry(RECORD, built, entries)


def section(digest: str, heading: str) -> list:
    return [line for line in digest.split(f"## {heading}")[1].split("\n## ")[0].splitlines() if line.startswith("- ")]


class TwoAsksOnOneLine(unittest.TestCase):
    def setUp(self):
        self.built, self.entries, self.digest, self.carried = replay()

    def test_the_replay_has_both_asks_on_one_line_and_proposes_only_the_eligible_one(self):
        asks = {i["title"]: i["line"] for i in self.built["uncaptured"]}
        self.assertEqual(asks, {ELIGIBLE: 3, OUTWARD: 3})
        self.assertEqual([e["title"] for e in self.entries], [ELIGIBLE])

    def test_only_the_eligible_ask_is_proposed_in_the_not_captured_section(self):
        lines = section(self.digest, "Asked for in the call, not captured anywhere")
        [eligible] = [line for line in lines if line.startswith(f"- {ELIGIBLE}")]
        [outward] = [line for line in lines if line.startswith(f"- {OUTWARD}")]
        self.assertIn("proposed in the tracker", eligible)
        self.assertNotIn("proposed in the tracker", outward)
        self.assertIn("not filed this run", outward)

    def test_only_the_eligible_ask_is_proposed_in_the_handoff_brief(self):
        lines = section(self.digest, "Handoff brief")
        [eligible] = [line for line in lines if line.startswith(f"- {ELIGIBLE}")]
        [outward] = [line for line in lines if line.startswith(f"- {OUTWARD}")]
        self.assertIn("[proposed]", eligible)
        self.assertNotIn("[proposed]", outward)

    def test_only_the_eligible_ask_is_carried_as_proposed(self):
        proposed = {c["title"]: c["proposed"] for c in self.carried}
        self.assertEqual(proposed, {ELIGIBLE: True, OUTWARD: False})

    def test_the_carried_block_reads_back_the_same(self):
        block = wrapup.block(wrapup.fingerprint(RECORD), RECORD["date"], None, self.carried)
        parsed = {i["title"]: i["proposed"] for i in wrapup.parse_block(block)["items"]}
        self.assertEqual(parsed, {ELIGIBLE: True, OUTWARD: False})


if __name__ == "__main__":
    unittest.main()
