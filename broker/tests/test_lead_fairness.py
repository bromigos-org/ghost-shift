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
    def test_concurrent_fetches_cover_the_queue_without_removing_requests(self) -> None:
        for number in range(50):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        with ThreadPoolExecutor(max_workers=5) as pool:
            reads = [pool.submit(self.broker.lead.pending, "example", self.now) for _ in range(5)]
            offered = [item["request_id"] for read in reads for item in json.loads(read.result(timeout=5))["requests"]]
        self.assertEqual(sorted(offered), [f"{number:032x}" for number in range(50)])
        self.assertEqual(self.outcomes()["results"], [])
        self.assertEqual(self.send(lead_request(request_id="f" * 32))[0], 429)

    def test_replayed_fetch_does_not_advance_and_audit_reports_queue_age(self) -> None:
        for number in range(30):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        self.now += 60
        token = sign(tick_claims())
        status, first = self.pending(token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(first)["queue"], {"pending": 30, "served": 10, "oldest_age_seconds": 60})
        audit = self.lines[-1]
        self.assertEqual((audit["pending"], audit["served"], audit["oldest_age_seconds"]), (30, 10, 60))
        self.assertEqual(self.pending(token)[0], 403)
        self.assertEqual([item["request_id"] for item in self.waiting()], [f"{number:032x}" for number in range(10, 20)])

    def test_unanswered_heads_do_not_starve_a_later_runnable_request(self) -> None:
        queue = broker.LeadQueue()
        github = fx.FakeGitHub()
        github.add_repo("app")
        github.add_repo("site")
        github.checks[("site", fx.TIP)] = [fx.check()]
        github.fail["open_items:app"] = GitHubError(502, "GET", "issues", "Bad Gateway")
        for number in range(50):
            item = request(number, repo="site" if number == 49 else "app")
            self.assertEqual(queue.add("acme", item["request_id"], json.dumps(item), self.now), "queued")
        actions = []
        for _ in range(5):
            offered = json.loads(queue.pending("acme", self.now))["requests"]
            plan = planner.build_plan(fx.cfg(), github, fx.NOW, 2, (),
                                      lead={"requests": offered, "policy": POLICY, "autostart": True})
            filed = [action for action in plan["actions"] if action["type"] == "file_lead_ticket"]
            self.assertLessEqual(len(filed), planner.MAX_LEAD_REQUESTS)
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

    def test_restart_keeps_rotation_without_resetting_expiry_or_capacity(self) -> None:
        for number in range(50):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        first = self.waiting()
        state = self.broker.lead.snapshot(self.now)
        restored = broker.LeadQueue()
        self.assertEqual(restored.restore(json.loads(json.dumps(state)), self.now), 50)
        second = json.loads(restored.pending("example", self.now))["requests"]
        self.assertFalse({item["request_id"] for item in first} & {item["request_id"] for item in second})
        self.assertEqual(restored.add("example", "f" * 32, json.dumps(lead_request(request_id="f" * 32)), self.now), "full")
        self.assertEqual(json.loads(restored.pending("example", self.now + broker.LEAD_PENDING_SECONDS + 1))["requests"], [])
        self.assertEqual(len(json.loads(restored.results("example", 0, self.now))["results"]), 50)

    def test_byte_limited_batches_advance_only_past_requests_actually_served(self) -> None:
        for number in range(3):
            self.assertEqual(self.send(lead_request(request_id=f"{number:032x}"))[0], 200)
        size = len(json.dumps(lead_request(), separators=(",", ":")))
        with mock.patch.object(broker, "MAX_LEAD_SERVED_BYTES", size + 500):
            batches = [self.waiting() for _ in range(3)]
        self.assertEqual([[item["request_id"] for item in batch] for batch in batches],
                         [[f"{number:032x}"] for number in range(3)])
