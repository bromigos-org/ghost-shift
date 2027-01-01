"""Grooming's order on one backlog that mixes every cycle (ticket 6649, part 1
of ticket 4111): what other open items wait on first, then this week's cycle,
then next week's, then items in neither, with ties broken by priority and
then age. `groom.order_key` is that order; the tick sorts by it under
business.yml `work_order: before`. tests/test_groom_cycle_order.py checks
each key in pairs; here all of them are mixed in one set.

The rows have the shape the broker gives them: `cycle` is "current" or
"next" when the item is in this week's or next week's cycle and absent
otherwise (broker/broker.py, the backlog's cycle read, `row["cycle"] =
cycle["when"]` for those two only; `catalog_cycles` says which is which).
Blockers come from the items' own "Depends on" words, as the tick counts
them (`groom.waited_on` of the texts it read)."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import groom  # noqa: E402

import fake_github as fx  # noqa: E402
import test_groom as tg  # noqa: E402
import test_plane as tp  # noqa: E402


def item(ref, created_at, priority="none", cycle=None):
    row = {"ref": ref, "created_at": created_at, "priority": priority}
    if cycle is not None:
        row["cycle"] = cycle
    return row


# The numbers are mixed up on purpose: neither the input order nor the
# reference gives the expected order.
MIXED = [
    item("ACME-1", "2026-12-21T00:00:00Z", "urgent"),                   # neither, urgent
    item("ACME-2", "2026-12-15T00:00:00Z", "medium", "next"),           # next, medium, newer
    item("ACME-3", "2026-12-24T00:00:00Z", "none"),                     # blocker (2 wait), neither, newest
    item("ACME-4", "2026-12-01T00:00:00Z", "none", "current"),          # current, none, newer
    item("ACME-5", "2026-10-01T00:00:00Z", "none"),                     # neither, none, oldest of all
    item("ACME-6", "2026-12-20T00:00:00Z", "high", "current"),          # current, high
    item("ACME-7", "2026-12-23T00:00:00Z", "none", "next"),             # blocker (1 waits), next
    item("ACME-8", "2026-11-01T00:00:00Z", "none", "current"),          # current, none, older
    item("ACME-9", "2026-12-22T00:00:00Z", "urgent", "next"),           # next, urgent
    item("ACME-10", "2026-10-15T00:00:00Z", "medium", "next"),          # next, medium, older
    item("ACME-11", "2026-12-25T00:00:00Z", "none", "current"),         # blocker (1 waits), current
    item("ACME-12", "2026-11-20T00:00:00Z", "medium"),                  # neither, medium
]
# The items that wait, in their own words: the tick reads each text with
# `groom.parse_text` (planner `item_fields`) and counts with `groom.waited_on`.
WAITING = {"ACME-40": "<p>Depends on ACME-3.</p>", "ACME-41": "<p>Depends on ACME-3 and ACME-7.</p>",
           "ACME-42": "<p>Depends on ACME-11.</p>"}
TEXTS = {ref: groom.parse_text(f"Use what {ref} keeps", tg.GOOD + words) for ref, words in WAITING.items()}
EXPECTED = [
    "ACME-3",                           # most waited on
    "ACME-11", "ACME-7",                # one waits on each: this week's before next week's
    "ACME-6", "ACME-8", "ACME-4",       # this week's: high, then the older of the two with none
    "ACME-9", "ACME-10", "ACME-2",      # next week's: urgent, then the older medium
    "ACME-1", "ACME-12", "ACME-5",      # neither: urgent, medium, none, though ACME-5 is the oldest of all
]


def order(rows, waits):
    return [r["ref"] for r in sorted(rows, key=lambda r: groom.order_key(r, waits))]


class MixedCycles(unittest.TestCase):
    def test_blockers_then_current_next_and_neither_by_priority_and_age(self):
        waits = groom.waited_on(TEXTS)
        self.assertEqual(waits, {"ACME-3": 2, "ACME-7": 1, "ACME-11": 1}, "read from the items' own \"Depends on\" words")
        self.assertEqual(order(MIXED, waits), EXPECTED)

    def test_whatever_order_the_rows_come_in(self):
        waits = groom.waited_on(TEXTS)
        self.assertEqual(order(list(reversed(MIXED)), waits), EXPECTED)
        for seed in range(25):
            rows = list(MIXED)
            random.Random(seed).shuffle(rows)
            self.assertEqual(order(rows, waits), EXPECTED, f"shuffled with seed {seed}")

    def test_each_tier_is_whole_and_in_place(self):
        waits = groom.waited_on(TEXTS)

        def tier(ref):
            row = next(r for r in MIXED if r["ref"] == ref)
            return "blocker" if waits.get(ref) else row.get("cycle", "neither")
        self.assertEqual([tier(ref) for ref in order(MIXED, waits)],
                         ["blocker"] * 3 + ["current"] * 3 + ["next"] * 3 + ["neither"] * 3)

    def test_without_blockers_the_cycle_decides_first(self):
        self.assertEqual(order(MIXED, {}), ["ACME-6", "ACME-8", "ACME-4", "ACME-11",
                                            "ACME-9", "ACME-10", "ACME-2", "ACME-7",
                                            "ACME-1", "ACME-12", "ACME-5", "ACME-3"])

    def test_age_breaks_a_tie_of_priority_in_every_cycle(self):
        for cycle in ("current", "next", None):
            rows = [item("ACME-1", "2026-12-20T00:00:00Z", "medium", cycle), item("ACME-2", "2026-11-20T00:00:00Z", "medium", cycle),
                    item("ACME-3", "2026-12-01T00:00:00Z", "medium", cycle)]
            self.assertEqual(order(rows, {}), ["ACME-2", "ACME-3", "ACME-1"], f"oldest first in cycle {cycle}")
            rows = [item("ACME-1", "2026-10-01T00:00:00Z", "none", cycle), item("ACME-2", "2026-12-24T00:00:00Z", "high", cycle)]
            self.assertEqual(order(rows, {}), ["ACME-2", "ACME-1"], f"priority before age in cycle {cycle}")


class MixedCyclesInTheTick(tp.Base):
    """The same order where it is used: the tick's grooming, one promotion a tick."""
    plan = tg.Planned.plan

    def setUp(self):
        super().setUp()
        self.cfg = tp.cfg(tp.PLANE + "\nwork_order: before\n")

    def test_the_tick_promotes_a_mixed_cycle_backlog_in_that_order(self):
        def row(n, days, **over):
            return tg.row(n, name=f"Keep the last line of file {n}", created_at=fx.ago(days=days), **over)
        rows = [row(21, 1, priority="urgent"),                       # neither, urgent
                row(22, 20, cycle="next"),                           # next, none, old
                row(23, 2, cycle="current"),                         # current, none, new
                row(24, 1, cycle="current", priority="high"),        # current, high
                row(25, 1),                                          # neither, none: but ACME-41 waits on it
                row(26, 2, cycle="next", priority="high"),           # next, high
                row(27, 30, cycle="current")]                        # current, none, old
        waiting = tg.row(41, name="Use what file 25 keeps", description_html=tg.GOOD + "<p>Depends on ACME-25.</p>", created_at=fx.ago(days=40))
        got = []
        policy = tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1"))
        for _ in range(len(rows)):
            p = self.plan(*rows, waiting, policy=policy)
            promoted = [a["item"]["ref"] for a in self.filed(p)]
            self.assertEqual(len(promoted), 1, f"one a tick, after {got}")
            self.assertNotIn("ACME-41", promoted, "it waits on an open item")
            got += promoted
            rows = [r for r in rows if f"ACME-{r['sequence_id']}" not in got]
        self.assertEqual(got, ["ACME-25", "ACME-24", "ACME-27", "ACME-23", "ACME-26", "ACME-22", "ACME-21"])


if __name__ == "__main__":
    unittest.main()
