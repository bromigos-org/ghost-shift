"""Reports about the agent system from a company's calls (systemreports.py;
docs/meetings.md, "Complaints about the system"): one business's
tick leaves its wrap-ups' reports with its broker, the home's broker reads
them from its peer's holds port, and the home's tick is handed them.

Two brokers stand in for the lab's two instances: B is a tenant's (its
business `other`), A the home's (`example`).

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import holds  # noqa: E402
import systemreports  # noqa: E402
import test_broker  # noqa: E402
from test_broker import KEYS, NOW, Source, jwks, sign, tick_claims  # noqa: E402
from test_holds import CONFIG_A, CONFIG_B, other_tick  # noqa: E402

PEER_B = "http://agent-broker.agent-broker-other.svc.cluster.local:8089"


def setUpModule():
    test_broker.setUpModule()


def report(line=123, title="Stop the brief from repeating last week's numbers", **changes) -> dict:
    made = {"identity": f"meeting/2026-11-29/L{line:04d}", "title": title,
            "text": "### What\n\nThe brief repeated last week's numbers.\n\n### Why\n\nIt was said in other's call of 2026-11-29.",
            "link": "https://docs.google.com/document/d/abc/edit"}
    made.update(changes)
    return made


class SystemReports(unittest.TestCase):
    def setUp(self):
        self.now = float(NOW)
        self.lines = []
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.a = self.make(CONFIG_A)
        self.b = self.make(CONFIG_B)
        self.port_b = holds.HoldsPort(self.b.holds, log=lambda **f: None, clock=lambda: self.now, reports=self.b.system_reports)
        self.puller_a = systemreports.Puller(self.a.system_reports, (PEER_B,), log=lambda **f: self.lines.append(f), clock=lambda: self.now,
                                             fetch=self.fetch_b)
        self.served = None

    def make(self, config):
        settings = broker.parse_config(json.dumps(config))
        keys = broker.Jwks(Source(jwks(("key-1", KEYS["github"]))), settings.jwks_ttl_seconds, settings.jwks_max_stale_seconds,
                           settings.jwks_refetch_seconds, clock=lambda: 1000.0, log=lambda **f: None)
        return broker.Broker(settings=settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def fetch_b(self, url):
        self.assertEqual(url, PEER_B)
        if self.served is not None:
            return self.served
        status, answer = self.port_b.handle("GET", "/v1/system/reports", {}, "192.0.2.34")
        self.assertEqual(status, 200)
        return json.dumps(answer).encode()

    def fresh(self, make) -> str:
        return sign(make(iat=int(self.now) - 5, nbf=int(self.now) - 300, exp=int(self.now) + 295))

    def send_b(self, *reports, body=None, make=other_tick):
        body = body if body is not None else json.dumps({"schema": 1, "reports": list(reports)}).encode()
        return self.b.handle("POST", "/v1/system/reports", {"authorization": f"Bearer {self.fresh(make)}"}, "192.0.2.30", body)

    def pending_a(self):
        status, answer = self.a.handle("GET", "/v1/system/pending", {"authorization": f"Bearer {self.fresh(tick_claims)}"}, "192.0.2.31")
        self.assertEqual(status, 200)
        return answer if isinstance(answer, dict) else json.loads(answer)

    def test_a_tenants_report_reaches_the_homes_tick_by_reading_never_by_writing(self):
        status, answer = self.send_b(report())
        self.assertEqual((status, answer), (200, {"schema": 1, "kept": 1}))
        self.assertEqual(self.pending_a()["reports"], [], "not before the home's broker read its peer")
        self.puller_a.pull_once()
        self.assertEqual(self.pending_a()["reports"], [{"business": "other", **report()}])
        # The business is the token's: the tenant's own broker never hands its own reports to its tick.
        status, answer = self.b.handle("GET", "/v1/system/pending", {"authorization": f"Bearer {self.fresh(other_tick)}"}, "192.0.2.31")
        self.assertEqual(answer["reports"], [])
        # Logged by counts, never the words.
        kept = [l for l in self.lines if l.get("event") == "system_reports"]
        self.assertTrue(kept and kept[-1].get("reports") == 1)
        self.assertNotIn("repeated last week", json.dumps(self.lines))

    def test_a_report_sent_every_tick_is_one_report_and_ends_after_a_week(self):
        for _ in range(3):
            self.assertEqual(self.send_b(report())[0], 200)
        self.assertEqual(len(self.port_b.handle("GET", "/v1/system/reports", {}, "")[1]["reports"]), 1)
        self.now += systemreports.KEEP_SECONDS + 1
        self.assertEqual(self.port_b.handle("GET", "/v1/system/reports", {}, "")[1]["reports"], [])

    def test_a_busy_week_loses_none_and_what_no_answer_can_hold_is_counted(self):
        """The 41st report of a week pushed out the oldest, and the log did not say so."""
        for start in (0, 40, 80):
            self.assertEqual(self.send_b(*[report(line=start + n) for n in range(1, 41)])[0], 200)
            self.now += 1
        self.puller_a.pull_once()
        self.assertEqual({r["identity"] for r in self.pending_a()["reports"]}, {f"meeting/2026-11-29/L{n:04d}" for n in range(1, 121)})
        self.assertFalse([l for l in self.lines if l.get("dropped") or l.get("left")])
        for start in range(0, 400, 40):
            self.now += 1
            self.send_b(*[report(line=1000 + start + n, text="w" * 2400) for n in range(1, 41)])
        raw = self.fetch_b(PEER_B)
        self.assertLessEqual(len(raw), systemreports.MAX_PEER_BYTES, "a peer still reads it")
        self.assertIn("L1400", raw.decode())
        self.assertNotIn("L0001", raw.decode())
        self.assertTrue([l for l in self.lines if l.get("event") == "system_reports" and l.get("dropped")])

    def test_a_report_of_another_shape_is_refused_and_keeps_nothing(self):
        for bad in (report(identity="schedule/x/1/1"), report(link="http://example.invalid/x"), report(title="two\nlines"),
                    {**report(), "speaker": "someone"}):
            self.assertEqual(self.send_b(bad)[0], 400, bad)
        self.assertEqual(self.send_b(body=b"not json")[0], 400)
        self.assertEqual(self.port_b.handle("GET", "/v1/system/reports", {}, "")[1]["reports"], [])

    def test_only_the_ticks_identity_is_taken(self):
        status, _answer = self.b.handle("POST", "/v1/system/reports", {}, "192.0.2.30", json.dumps({"schema": 1, "reports": [report()]}).encode())
        self.assertEqual(status, 403)
        self.assertEqual(self.b.handle("GET", "/v1/system/reports", {}, "192.0.2.30", b"")[0], 405)

    def test_a_peer_answer_out_of_shape_is_not_believed_and_the_last_one_is_kept(self):
        self.send_b(report())
        self.puller_a.pull_once()
        self.served = b'{"schema": 1, "reports": "everything"}'
        self.puller_a.pull_once()
        self.assertEqual(len(self.pending_a()["reports"]), 1)
        self.served = json.dumps({"schema": 1, "reports": [{"business": "other", **report(line=9), "at": NOW + 10 ** 6}]}).encode()
        self.assertEqual(systemreports.parse_peer_answer(self.served, NOW), [], "a report from the future is not believed")

    def test_the_holds_port_still_serves_holds(self):
        status, answer = self.port_b.handle("GET", "/v1/holds", {}, "")
        self.assertEqual((status, answer), (200, {"schema": 1, "holds": []}))
        self.assertEqual(self.port_b.handle("POST", "/v1/system/reports", {}, "")[0], 405)


if __name__ == "__main__":
    unittest.main()
