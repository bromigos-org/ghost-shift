""""This first", "not now" and a priority as one update to the tracker, and
what the tick does with "not now" (agentlib/workorder.py; docs/lead.md, "Which
ticket is next")."""

import unittest

import test_groom as tg
import test_plane as tp
import test_work_order_tick as tw
from agentlib import ticketshape, trackers, workorder as wo


class Update(unittest.TestCase):
    def test_an_update_carries_one_of_the_words_or_nothing(self):
        for word in wo.WORDS:
            self.assertEqual(trackers.update(tp.uid(7), tp.PROJECT, "order/1", "Asked for.", order=word)["order"], word)
        for other in ("", "first", "soon"):
            self.assertNotIn("order", trackers.update(tp.uid(7), tp.PROJECT, "order/1", "Asked for.", order=other))

    def test_a_filing_never_says_not_now_of_itself(self):
        made, _why, _notes = ticketshape.check({"title": "Fix the parser", "why": "It drops a line.", "acceptance": "The test passes.", "kind": "fix", "repo": "app",
                                                "size": 10, "evidence": ["app#1"], "labels": ["not-now", "ui"]})
        self.assertEqual(made["labels"], ["ui"])


class NotNow(tw.StartLine):
    def test_it_is_not_promoted(self):
        p = self.plan(tg.row(21, labels=["not-now"], priority="urgent"), tg.row(22, name="Keep the last line of file 22"))
        self.assertEqual(self.refs(p), ["ACME-22"])
        self.assertIn("marked it \"not now\"", self.note(p))

    note = tg.Planned.note

    def test_one_promoted_before_waits_and_says_so_and_the_next_one_goes(self):
        self.ready(7, 8)
        rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None, labels=labels) for n, labels in ((7, ["Not-Now"]), (8, []))]
        p = self.plan(*rows)
        self.assertEqual([a["issue"] for a in p["actions"] if a["type"] == "work"], [508])
        (wait,) = [w for w in p["waiting"] if w.get("number") == 507]
        self.assertEqual(wait["kind"], "parked")
        self.assertIn("ACME-7 \"not now\"", wait["why"])

    def test_it_gives_what_it_waits_on_nothing(self):
        rows = {f.ref: f for f in (wo.Facts(ref="A-1"), wo.Facts(ref="A-2", priority="urgent", not_now=True), wo.Facts(ref="A-3", priority="medium"))}
        order = wo.Order("2026-12-17", rows, {"A-2": ["A-1"]})
        self.assertLess(order.key(rows["A-3"]), order.key(rows["A-1"]))


# The start line's own cases run in their own module.
for _name in [name for name in dir(tw.StartLine) if name.startswith("test_")]:
    if _name not in vars(NotNow):
        setattr(NotNow, _name, None)


if __name__ == "__main__":
    unittest.main()
