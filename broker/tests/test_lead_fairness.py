import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from test_broker import LeadCase, broker, lead_request, lead_result, setUpModule, sign, tick_claims

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_github as fx
from agentlib import planner
from agentlib.github import GitHubError
from test_lead_tick import POLICY, request


class LeadFairness(LeadCase):
    def test_the_tick_is_served_everything_that_waits(self) -> None:
        """2026-12-22: up to 95 waited behind a count of 30, the oldest for eight hours."""
        for number in range(200):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        found = json.loads(self.broker.lead.pending("example", self.now))
        self.assertEqual((len(found["requests"]), found["queue"]["pending"], found["queue"]["served"]), (200, 200, 200))
        self.assertLess(len(json.dumps(found)), broker.MAX_LEAD_SERVED_BYTES)

    def test_a_tick_on_an_older_engine_comes_round_to_every_request(self) -> None:
        """It looks at the first 30 of what it is handed; none of these is answered (they wait by design)."""
        for number in range(100):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        looked: set = set()
        for _tick in range(4):
            self.now += 600
            found = json.loads(self.broker.lead.pending("example", self.now))["requests"]
            self.assertEqual(len(found), 100)
            looked |= {item["request_id"] for item in found[:30]}
        self.assertEqual(len(looked), 100)

    def test_concurrent_fetches_cover_the_queue_without_removing_requests(self) -> None:
        full, served = broker.MAX_LEAD_PENDING, broker.MAX_LEAD_PENDING // 5
        for number in range(full):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        reads_needed = -(-full // served)
        with mock.patch.multiple(broker, MAX_LEAD_SERVED=served, LEAD_TURN=served), ThreadPoolExecutor(max_workers=reads_needed) as pool:
            reads = [pool.submit(self.broker.lead.pending, "example", self.now) for _ in range(reads_needed)]
            offered = [item["request_id"] for read in reads for item in json.loads(read.result(timeout=5))["requests"]]
        self.assertEqual(sorted(offered), [f"{number:032x}" for number in range(full)])
        self.assertEqual(self.outcomes()["results"], [])
        self.assertEqual(self.send(lead_request(request_id="f" * 32))[0], 429)

    @mock.patch.object(broker, "MAX_LEAD_SERVED", 30)
    def test_replayed_fetch_does_not_advance_and_audit_reports_queue_age(self) -> None:
        served = broker.MAX_LEAD_SERVED
        for number in range(3 * served):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        self.now += 60
        token = sign(tick_claims())
        status, first = self.pending(token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(first)["queue"], {"pending": 3 * served, "served": served, "oldest_age_seconds": 60,
                                                     "seen": 3 * served, "seen_most": broker.MAX_LEAD_SEEN})
        audit = self.lines[-1]
        self.assertEqual((audit["pending"], audit["served"], audit["oldest_age_seconds"]), (3 * served, served, 60))
        self.assertEqual(self.pending(token)[0], 403)
        self.assertEqual([item["request_id"] for item in self.waiting()], [f"{number:032x}" for number in range(served, 2 * served)])

    def test_unanswered_heads_do_not_starve_a_later_runnable_request(self) -> None:
        queue = broker.LeadQueue()
        github = fx.FakeGitHub()
        github.add_repo("app")
        github.add_repo("site")
        github.checks[("site", fx.TIP)] = [fx.check()]
        github.fail["open_items:app"] = GitHubError(502, "GET", "issues", "Bad Gateway")
        for number in range(50):
            item = request(number, repo="site" if number == 49 else "app")  # 50 < MAX_LEAD_PENDING
            self.assertEqual(queue.add("acme", item["request_id"], json.dumps(item), self.now), "queued")
        actions = []
        for _ in range(-(-50 // broker.MAX_LEAD_SERVED)):     # once round the queue
            offered = json.loads(queue.pending("acme", self.now))["requests"]
            plan = planner.build_plan(fx.cfg(), github, fx.NOW, 2, (),
                                      lead={"requests": offered, "policy": POLICY, "autostart": True})
            filed = [action for action in plan["actions"] if action["type"] == "file_lead_ticket"]
            actions.extend(filed)
        self.assertEqual([action["request"]["request_id"] for action in actions], [f"{49:032x}"])
        self.assertEqual(actions[0]["outcome"], "start")
        queue.record("acme", [lead_result(request_id=f"{49:032x}")], self.now)
        self.assertEqual(queue.add("acme", f"{49:032x}", json.dumps(request(49)), self.now), "known")
        remaining = []
        for _ in range(5):
            remaining.extend(item["request_id"] for item in json.loads(queue.pending("acme", self.now))["requests"])
        self.assertNotIn(f"{49:032x}", remaining)
        self.assertEqual(set(remaining), {f"{number:032x}" for number in range(49)})

    @mock.patch.object(broker, "MAX_LEAD_SERVED", 30)
    def test_a_stream_of_new_requests_never_starves_the_old_ones(self) -> None:
        """2026-12-15: 58 waited and new requests came every tick. The cursor
        went round in arrival order, so once it had passed requests that wait
        by design (capped proposals), the new arrivals always lay ahead of it
        and it never came back: five proposals were not served for hours. The
        least recently touched go first, so a request served once is served
        again before newer ones are served a second time."""
        served = broker.MAX_LEAD_SERVED
        old = [f"{number:032x}" for number in range(served)]
        for request_id in old:
            self.assertEqual(self.send(lead_request(request_id=request_id))[0], 200)
        first = {item["request_id"] for item in json.loads(self.broker.lead.pending("example", self.now))["requests"]}
        self.assertEqual(first, set(old), "each served once; none answered (they wait by design)")
        again: set = set()
        fresh = 10 ** 6
        for _tick in range(2):
            self.now += 600
            for _ in range(served):           # as many new ones as a tick serves, every tick
                fresh += 1
                self.assertEqual(self.send(lead_request(request_id=f"{fresh:032x}"))[0], 200)
            again |= {item["request_id"] for item in json.loads(self.broker.lead.pending("example", self.now))["requests"]}
        self.assertEqual(set(old) - again, set(), "served again within two ticks, however many new ones came")

    @mock.patch.object(broker, "MAX_LEAD_SERVED", 30)
    def test_restart_keeps_rotation_without_resetting_expiry_or_capacity(self) -> None:
        full = broker.MAX_LEAD_PENDING
        for number in range(full):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        first = self.waiting()
        state = self.broker.lead.snapshot(self.now)
        restored = broker.LeadQueue()
        self.assertEqual(restored.restore(json.loads(json.dumps(state)), self.now), full)
        second = json.loads(restored.pending("example", self.now))["requests"]
        self.assertFalse({item["request_id"] for item in first} & {item["request_id"] for item in second})
        self.assertEqual(restored.add("example", "f" * 32, json.dumps(lead_request(request_id="f" * 32)), self.now), "queue_full")
        self.assertEqual(json.loads(restored.pending("example", self.now + broker.LEAD_PENDING_SECONDS + 1))["requests"], [])
        self.assertEqual(len(json.loads(restored.results("example", 0, self.now))["results"]), full)

    def test_byte_limited_batches_advance_only_past_requests_actually_served(self) -> None:
        for number in range(3):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        size = len(json.dumps(lead_request(), separators=(",", ":")))
        with mock.patch.object(broker, "MAX_LEAD_SERVED_BYTES", size + 500):
            batches = [self.waiting() for _ in range(3)]
        self.assertEqual([[item["request_id"] for item in batch] for batch in batches],
                         [[f"{number:032x}"] for number in range(3)])
