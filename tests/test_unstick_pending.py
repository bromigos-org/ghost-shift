"""A stopped card whose move the lead already asked for is not offered to it
again while that move waits (ticket 4597; docs/lead.md, "Moving stopped work
on"). The broker keeps a request of the lead pending until the tick reports
its outcome (broker/broker.py `LeadQueue`: "kept ... until the tick reports
its outcome or LEAD_PENDING_SECONDS have passed"), so a move the tick leaves
unanswered (past `per_tick`) comes back to the next tick by itself: offering
its card again only buys a second reading of the same card.

2026-12-22, from the lead's log: 67 answers in 24 hours on 35 cards, 32 of
them re-offers of a card whose queued move had not yet been applied."""

import json
import os
import sys
import unittest
from unittest import mock

import test_unstick as tu  # first: its fake_github puts scripts/ on the path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The real broker, as tests/test_groom_tick.py imports it, without leaving broker/ on the path.
with mock.patch.object(sys, "path", [os.path.join(ROOT, "broker"), os.path.join(ROOT, "scripts"), *sys.path]):
    import broker  # noqa: E402
    import lead_tick  # noqa: E402

BROKER_NOW = 1_800_000_000.0


class PendingMove(unittest.TestCase):
    # The same planner, fake GitHub and policy as the unstick tests (tests/test_unstick.py `Planned`).
    setUp = tu.Planned.setUp
    stopped = tu.Planned.stopped
    plan = tu.Planned.plan
    moves = tu.Planned.moves

    def offered(self, p) -> set:
        return {entry["card"] for entry in p["unstick_queue"]}

    def test_a_card_whose_move_waits_past_the_cap_is_not_offered_again(self):
        """per_tick is 2 here: the third move is left unanswered, pending at the broker; its card is not in the feed."""
        for n in (12, 13, 14, 15):
            self.stopped(n)
        self.assertEqual(self.offered(self.plan()), {"app#12", "app#13", "app#14", "app#15"}, "before any move, every card is offered")
        p = self.plan([tu.request(f"app#{n}", request_id=f"{n:032x}") for n in (12, 13, 14)])
        self.assertEqual({a["card"] for a in self.moves(p)}, {"app#12", "app#13"})
        self.assertEqual({r["request_id"] for r in p["lead_results"]}, {f"{12:032x}", f"{13:032x}"}, "app#14's move waits, unanswered")
        self.assertNotIn("app#14", self.offered(p), "its answer is given and waits: not offered again")
        self.assertIn("app#15", self.offered(p), "a card the lead has not answered is offered as before")

    def test_once_the_waiting_move_is_answered_the_card_is_offered_as_before(self):
        """The move the lead asked for is refused (not a move this card allows): answered, so the card is the lead's again."""
        self.stopped(12)
        p = self.plan([tu.request("app#12", move="writer")])
        self.assertEqual(self.moves(p), [])
        self.assertEqual([r["rule"] for r in p["lead_results"]], ["unstick.not-allowed"])
        self.assertEqual(self.offered(p), {"app#12"})

    def test_through_the_real_broker_the_waiting_move_comes_back_and_its_card_stays_out(self):
        """The real broker's queue between two ticks, as the tick uses it (scripts/lead_tick.py `_results`; the
        steps as in tests/test_groom_tick.py `OneTick.tick`): the lead leaves three moves (`parse_lead_request`,
        `LeadQueue.add`); the first tick carries out two (per_tick 2) and leaves the third unanswered, so the broker
        keeps it pending (`LeadQueue.record` drops only what was answered) and its card is not offered; the next
        tick is served it again, carries it out, and nothing waits."""
        for n in (12, 13, 14, 15):
            self.stopped(n)
        queue = broker.LeadQueue()
        for n in (12, 13, 14):
            data = broker.parse_lead_request(json.dumps(tu.request(f"app#{n}", request_id=f"{n:032x}")).encode(), "acme")
            self.assertIsNotNone(data, "the broker takes the move as the lead sends it")
            self.assertEqual(queue.add("acme", data["request_id"], json.dumps(data, separators=(",", ":")), BROKER_NOW), "queued")

        def tick(at: float) -> dict:
            served = json.loads(queue.pending("acme", at))["requests"]
            p = self.plan(served)
            queue.record("acme", lead_tick._results(p), at)
            return p

        p = tick(BROKER_NOW + 60)
        self.assertEqual({a["card"] for a in self.moves(p)}, {"app#12", "app#13"})
        waiting = json.loads(queue.pending("acme", BROKER_NOW + 120))
        self.assertEqual([r["request_id"] for r in waiting["requests"]], [f"{14:032x}"], "the broker still holds app#14's move")
        self.assertNotIn("app#14", self.offered(p), "its move waits at the broker: not offered again")
        self.assertIn("app#15", self.offered(p))

        p = tick(BROKER_NOW + 360)
        self.assertEqual({a["card"] for a in self.moves(p)}, {"app#14"}, "the next tick carries out the move that waited")
        self.assertEqual(json.loads(queue.pending("acme", BROKER_NOW + 420))["requests"], [], "answered: nothing waits")


if __name__ == "__main__":
    unittest.main()
