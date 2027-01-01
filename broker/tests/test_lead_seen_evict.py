"""The broker's memory of the lead's request ids at its most (ticket 4174,
2026-12-24): it forgets its oldest ids that no longer wait instead of
refusing every new request, and keeps the newest seen-time it forgot (the
watermark). A request decided at or before it, plus
LEAD_FORGOTTEN_MARGIN_SECONDS, is refused, so a forgotten id is never taken
twice; the watermark survives a restart."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import LeadCase, lead_request, lead_result  # noqa: E402


def setUpModule():
    test_broker.setUpModule()           # the signing keys the tick's token is made with


def request_id(n):
    return f"{n:032x}"


def decided(at):
    return at - 60.0                     # the lead decides a minute before the broker sees it


class Forgets(unittest.TestCase):
    """LeadQueue.add on its own, with a memory of three ids."""

    def setUp(self):
        self.queue = broker.LeadQueue()
        patches = [mock.patch.object(broker, "MAX_LEAD_SEEN", 3), mock.patch.object(broker, "MAX_LEAD_PENDING", 100)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def take(self, n, at):
        self.assertEqual(self.queue.add("example", request_id(n), "{}", at, decided_at=decided(at)), "queued")

    def decide(self, *ns, at):
        self.queue.record("example", [lead_result(request_id=request_id(n)) for n in ns], at)

    def test_a_full_memory_forgets_the_oldest_instead_of_refusing(self):
        for n in range(3):
            self.take(n, 1000.0 + n)
        self.decide(0, 1, 2, at=1100.0)           # all three decided: none waits
        self.queue.record("example", [lead_result(request_id=request_id(1))], 1200.0)   # 1 touched again, later
        # Before 2026-12-24 this was `ids_full`.
        self.assertEqual(self.queue.add("example", request_id(9), "{}", 5000.0, decided_at=decided(5000.0)), "queued")
        seen = self.queue.snapshot(5000.0)["seen"]["example"]
        self.assertEqual(sorted(seen), [request_id(1), request_id(2), request_id(9)], "the oldest seen goes first: id 0 (seen at 1100, a tie broken by id)")
        self.assertEqual(self.queue.snapshot(5000.0)["forgotten"], {"example": 1100.0})
        self.assertEqual(self.queue.add("example", request_id(1), "{}", 5001.0, decided_at=decided(5001.0)), "known", "one remembered is still taken once")

    def test_a_replay_of_a_forgotten_id_is_refused_by_the_watermark(self):
        for n in range(3):
            self.take(n, 1000.0 + n)
        self.decide(0, 1, 2, at=1100.0)
        self.take(9, 5000.0)                       # forgets id 0, seen at 1100
        # Id 0 sent again with the decided_at it was first sent with: no longer known, refused by the watermark.
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 5010.0, decided_at=decided(1000.0)), "decided_before_forgotten")
        # A lead whose clock ran ahead of the broker's, within the margin, is refused too.
        ahead = 1100.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 5011.0, decided_at=ahead), "decided_before_forgotten")
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 5012.0, decided_at=None), "decided_before_forgotten",
                         "a decided_at that is no real time is never after the watermark")
        self.assertNotIn(request_id(0), self.queue.snapshot(5012.0)["pending"].get("example", {}), "never taken twice")
        # A new request decided after it is taken (memory full again: id 1 is forgotten for it).
        self.decide(9, at=5020.0)
        self.assertEqual(self.queue.add("example", request_id(10), "{}", 5030.0, decided_at=ahead + 1), "queued")

    def test_an_id_that_still_waits_is_never_forgotten(self):
        for n in range(3):
            self.take(n, 1000.0 + n)
        self.decide(0, at=1100.0)                 # only id 0 no longer waits
        self.take(9, 5000.0)                       # it is the one forgotten
        self.assertEqual(sorted(self.queue.snapshot(5000.0)["seen"]["example"]), [request_id(1), request_id(2), request_id(9)])
        # Now every id remembered waits: nothing can be forgotten, so it is full as before.
        self.assertEqual(self.queue.add("example", request_id(10), "{}", 5001.0, decided_at=decided(5001.0)), "ids_full")
        self.assertEqual(len(self.queue.snapshot(5001.0)["pending"]["example"]), 3)

    def test_without_anything_forgotten_decided_at_changes_nothing(self):
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 1000.0, decided_at=None), "queued")
        self.assertEqual(self.queue.add("example", request_id(1), "{}", 1001.0, decided_at=0.0), "queued")
        self.assertNotIn("example", self.queue.snapshot(1001.0)["forgotten"])

    def test_the_watermark_survives_a_restart(self):
        for n in range(3):
            self.take(n, 1000.0 + n)
        self.decide(0, 1, 2, at=1100.0)
        self.take(9, 5000.0)
        state = self.queue.snapshot(5000.0)
        again = broker.LeadQueue()
        again.restore(state, 5005.0)
        self.assertEqual(again.add("example", request_id(0), "{}", 5010.0, decided_at=decided(1000.0)), "decided_before_forgotten")
        # The restored watermark draws the same line: at it plus the margin refused, a second after it taken.
        edge = 1100.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS
        self.assertEqual(again.add("example", request_id(20), "{}", 5011.0, decided_at=edge), "decided_before_forgotten")
        self.assertEqual(again.add("example", request_id(21), "{}", 5012.0, decided_at=edge + 1), "queued")
        # Restored onto a queue that already forgot later ids, the later watermark stands (never moved back).
        later = broker.LeadQueue()
        for n in range(30, 33):
            self.assertEqual(later.add("example", request_id(n), "{}", 3000.0 + n, decided_at=None), "queued")
        later.record("example", [lead_result(request_id=request_id(n)) for n in range(30, 33)], 3100.0)
        self.assertEqual(later.add("example", request_id(39), "{}", 6000.0, decided_at=5990.0), "queued")   # forgets id 30, seen at 3100
        later.restore(state, 6005.0)
        self.assertEqual(later.add("example", request_id(40), "{}", 6010.0, decided_at=edge + 1), "decided_before_forgotten",
                         "decided after the restored watermark, but not after the later one")
        # A snapshot from before 2026-12-24 has no `forgotten`: with room in the memory (nothing to forget for it), a
        # request decided long ago is taken.
        older = {k: v for k, v in state.items() if k != "forgotten"}
        fresh = broker.LeadQueue()
        fresh.restore(older, 5005.0)
        with mock.patch.object(broker, "MAX_LEAD_SEEN", 4):
            self.assertEqual(fresh.add("example", request_id(0), "{}", 5010.0, decided_at=decided(1000.0)), "queued")

    def test_a_request_older_than_the_watermark_its_own_forgetting_makes_is_refused(self):
        for n in range(3):
            self.take(n, 1000.0 + n)
        self.decide(0, 1, 2, at=1100.0)           # no watermark yet; taking one more would forget id 0, seen at 1100
        self.assertEqual(self.queue.add("example", request_id(9), "{}", 5000.0, decided_at=1100.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS),
                         "decided_before_forgotten", "id 0 itself could come back so: decided before the line its forgetting draws")
        state = self.queue.snapshot(5000.0)
        self.assertEqual(sorted(state["seen"]["example"]), [request_id(0), request_id(1), request_id(2)], "a refused request forgets nothing")
        self.assertEqual(state["forgotten"], {})
        self.assertEqual(self.queue.add("example", request_id(9), "{}", 5001.0,
                                        decided_at=1100.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS + 1), "queued")

    def test_a_request_decided_further_ahead_than_the_margin_is_refused(self):
        # Taken, it could be forgotten at its seen-time and sent again with the same decided_at, past the watermark.
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 1000.0, decided_at=1000.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS + 1),
                         "decided_ahead")
        self.assertNotIn("example", self.queue.snapshot(1000.0)["seen"])
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 1000.0, decided_at=1000.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS), "queued")
        # The one taken at the edge: once forgotten, the same request sent again is refused by the watermark.
        self.queue.record("example", [lead_result(request_id=request_id(0))], 1000.0)
        for n in (1, 2):
            self.take(n, 2000.0 + n)
        self.decide(1, 2, at=2100.0)
        self.take(9, 5000.0)                       # forgets id 0, seen at 1000
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 5010.0, decided_at=1000.0 + broker.LEAD_FORGOTTEN_MARGIN_SECONDS),
                         "decided_before_forgotten")

    def test_a_request_refused_for_a_full_queue_forgets_nothing(self):
        with mock.patch.object(broker, "MAX_LEAD_PENDING", 1):
            self.take(0, 1000.0)
            self.decide(0, at=1100.0)
            self.take(1, 1001.0)
            self.decide(1, at=1101.0)
            self.take(2, 1002.0)                   # waits: the queue is full
            self.assertEqual(self.queue.add("example", request_id(9), "{}", 5000.0, decided_at=decided(5000.0)), "queue_full")
        state = self.queue.snapshot(5000.0)
        self.assertEqual(sorted(state["seen"]["example"]), [request_id(0), request_id(1), request_id(2)])
        self.assertEqual(state["forgotten"], {})
        # So id 0 sent again is still known, not judged by a watermark it never needed.
        self.assertEqual(self.queue.add("example", request_id(0), "{}", 5001.0, decided_at=decided(1000.0)), "known")

    def test_an_id_from_a_snapshot_before_the_bound_is_never_forgotten(self):
        # Before the decided_at bound, id 0 was taken at 1000 with a decided_at of 2000 (shaped by hand: the old broker
        # stored only the seen-time). Forgotten at the cap, the watermark would be 1000 and a replay with 2000 would pass.
        older = {"seq": 0, "seen": {"example": {request_id(0): 1000.0, request_id(1): 1001.0, request_id(2): 1002.0}}}
        queue = broker.LeadQueue()
        queue.restore(older, 4000.0)
        self.assertEqual(queue.add("example", request_id(9), "{}", 5000.0, decided_at=decided(5000.0)), "ids_full",
                         "nothing it remembers from before the bound may be forgotten")
        self.assertEqual(queue.add("example", request_id(0), "{}", 5010.0, decided_at=2000.0), "known")
        # The mark survives the next snapshot; ids taken since are forgotten as usual, the old ones never.
        again = broker.LeadQueue()
        again.restore(queue.snapshot(5010.0), 5010.0)
        self.assertEqual(sorted(again.snapshot(5010.0)["unbounded"]["example"]), [request_id(0), request_id(1), request_id(2)])
        with mock.patch.object(broker, "MAX_LEAD_SEEN", 4):
            self.assertEqual(again.add("example", request_id(10), "{}", 5020.0, decided_at=decided(5020.0)), "queued")
            again.record("example", [lead_result(request_id=request_id(10))], 5030.0)
            # Id 10, decided (seen) at 5030, is the one forgotten: the request taken for it is decided after 5030 plus the margin.
            self.assertEqual(again.add("example", request_id(11), "{}", 5400.0, decided_at=decided(5400.0)), "queued")
            self.assertEqual(sorted(again.snapshot(5400.0)["seen"]["example"]), [request_id(0), request_id(1), request_id(2), request_id(11)])
            self.assertEqual(again.add("example", request_id(0), "{}", 5050.0, decided_at=2000.0), "known")
        # They age out after LEAD_SEEN_SECONDS, as every id did before.
        later = 1000.0 + broker.LEAD_SEEN_SECONDS + 10
        again.add("example", request_id(12), "{}", later, decided_at=decided(later))
        self.assertEqual(again.snapshot(later)["unbounded"], {})

    def test_a_watermark_is_per_business(self):
        for n in range(3):
            self.take(n, 1000.0 + n)
        self.decide(0, 1, 2, at=1100.0)
        self.take(9, 5000.0)
        self.assertEqual(self.queue.add("other", request_id(0), "{}", 5010.0, decided_at=decided(1000.0)), "queued")


class ForgetsOnThePort(LeadCase):
    """POST /v1/lead/requests: what the lead is answered, and the audit line."""

    def test_a_replay_of_a_forgotten_id_is_refused_and_a_new_one_taken(self):
        early = self.now
        with mock.patch.object(broker, "MAX_LEAD_SEEN", 2):
            for n in range(2):
                self.assertEqual(self.send(lead_request(request_id=request_id(n))), (200, {"status": "queued"}))
            self.assertEqual(self.report([lead_result(request_id=request_id(n)) for n in range(2)])[0], 200)
            self.now = early + 86400           # a day later: the lead decides a new move
            later = "2027-01-16T07:59:00Z"
            self.assertEqual(self.send(lead_request(request_id=request_id(5), decided_at=later)), (200, {"status": "queued"}),
                             "a full memory forgets the oldest and takes the new request")
            # Id 0 sent again as it was first sent (decided 2027-01-15T07:59:00Z): forgotten, refused by the watermark.
            self.refused_lead(self.send(lead_request(request_id=request_id(0))), "decided_before_forgotten",
                              (400, {"error": "bad request", "reason": "decided_before_forgotten"}))
            self.assertEqual(self.last_lead()["request_id"], request_id(0))
            # A time of the right shape that is no real one cannot slip past it.
            self.refused_lead(self.send(lead_request(request_id=request_id(6), decided_at="2027-13-40T07:59:00Z")), "decided_before_forgotten",
                              (400, {"error": "bad request", "reason": "decided_before_forgotten"}))
        self.assertEqual(sorted(self.broker.lead.snapshot(self.now)["pending"]["example"]), [request_id(5)], "only the new request waits")

    def test_a_request_decided_ahead_of_the_broker_is_refused(self):
        # The broker's clock reads 2027-01-15T08:00:00Z (test_broker.NOW); 08:05:01 is past the margin.
        self.refused_lead(self.send(lead_request(request_id=request_id(7), decided_at="2027-01-15T08:05:01Z")), "decided_ahead_of_broker",
                          (400, {"error": "bad request", "reason": "decided_ahead"}))
        self.assertEqual(self.send(lead_request(request_id=request_id(7), decided_at="2027-01-15T08:05:00Z")), (200, {"status": "queued"}))


if __name__ == "__main__":
    unittest.main()
