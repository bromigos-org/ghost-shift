"""The handoff brief marks only the ask this run proposed:
two asks said on one line of the record share that line's key, and with
room for one proposal only one of them is proposed. The brief, like "Where
each ask went" (agentlib/wrapup.py `placement`), labels ask by ask, never
by line (`was_proposed`). tests/test_wrapup_one_line_two_asks.py covers an
outward neighbour; this covers the job's limit leaving no room for the
second ask. Fixtures only: the synthetic record of tests/fixtures/portable."""

from __future__ import annotations

import unittest

import test_wrapup as tw
from agentlib import wrapup

# Line 395 of the fixture call holds both asks.
SHARED = [
    tw.item("automation", "we can automate sample onboarding on all accounts", 395, title="Automate sample onboarding on all accounts",
            automation="scheduled", owner="Founder B"),
    tw.item("action", "We can send the demo website link to test users who say the trigger word", 395,
            title="Send the demo website link to test users", owner="Founder B"),
]


def section(digest: str, heading: str) -> list:
    return [line for line in digest.split(f"## {heading}", 1)[1].split("\n## ", 1)[0].splitlines() if line.startswith("- ")]


class HandoffMarksOnlyTheProposedAsk(unittest.TestCase):
    def setUp(self):
        record = dict(tw.RECORD, founders=["Founder A", "Founder B"])
        self.built = wrapup.build(tw.answer(SHARED), tw.RECORD_TEXT, set())
        # Room for one proposal: the other ask on the line is over the limit.
        self.entries = wrapup.tracker_entries(record, self.built, 1, company="Acme")
        self.digest = wrapup.render(record, self.built, self.entries)

    def test_both_asks_are_on_one_line_and_only_one_is_proposed(self):
        asks = [i for i in self.built["items"] if i["type"] in ("action", "automation")]
        self.assertEqual(len(asks), 2)
        self.assertEqual({i["line"] for i in asks}, {395})
        self.assertEqual(len(self.entries), 1)

    def test_the_handoff_brief_marks_only_the_proposed_ask(self):
        proposed = {i["title"] for i in self.built["items"] if i.get(wrapup.PROPOSED_AS)}
        self.assertEqual(len(proposed), 1)
        brief = section(self.digest, "Handoff brief")
        self.assertEqual(len(brief), 2)
        marked = [line for line in brief if "[proposed]" in line]
        self.assertEqual(len(marked), 1)
        self.assertTrue(marked[0].startswith(f"- {next(iter(proposed))} "), marked[0])

    def test_the_brief_agrees_with_where_each_ask_went(self):
        titles = [i["title"] for i in self.built["items"]]

        def title(line):
            return next(t for t in titles if line.startswith((f"- {t} ", f"- {t}:")))

        went = {title(line): "not yet a ticket" in line for line in section(self.digest, "Where each ask went")}
        brief = {title(line): "[proposed]" in line for line in section(self.digest, "Handoff brief")}
        self.assertEqual(len(went), 2)
        self.assertEqual(brief, went)


if __name__ == "__main__":
    unittest.main()
