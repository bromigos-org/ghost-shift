"""Holds on Claude accounts that hit a usage limit (holds.py; docs/security.md,
"Holds on a limited account"): one business's tick reports a limit, and
every business that shares the subscription, on this broker or on a peer
broker, is refused its token and told to bench it, until the reset.

Two brokers stand in for the lab's two instances (one per business), with
the same Claude tokens for accounts 1 and 2 (the Claude pool) and a token of
its own each for account 3.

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
import test_broker  # noqa: E402
from test_broker import AUDIENCE, KEYS, NOW, OWNER_ID, REPO, Source, claims, jwks, sign, tick_claims  # noqa: E402

POOL_ONE = "sk-ant-oat01-" + "p" * 80
POOL_TWO = "sk-ant-oat01-" + "q" * 80
OWN_A = "sk-ant-oat01-" + "a" * 80
OWN_B = "sk-ant-oat01-" + "b" * 80
OTHER_REPO, OTHER_ID, OTHER_OWNER = "other-org/agents", "3000003", "1000003"
OTHER_TICK = f"{OTHER_REPO}/.github/workflows/tick.yml@refs/heads/main"
OTHER_WORK = f"{OTHER_REPO}/.github/workflows/work.yml@refs/heads/main"
WORKFLOWS = {".github/workflows/work.yml": ["author", "second-review"], ".github/workflows/review.yml": ["review"],
             ".github/workflows/schedule.yml": ["schedule"]}
CONFIG_A = {"audience": AUDIENCE, "businesses": {"example": {"repository_owner_id": OWNER_ID, "repository_id": "2000002", "repository": REPO,
                                                             "default_branch": "main", "workflows": WORKFLOWS}}}
CONFIG_B = {"audience": AUDIENCE, "businesses": {"other": {"repository_owner_id": OTHER_OWNER, "repository_id": OTHER_ID, "repository": OTHER_REPO,
                                                           "default_branch": "main", "workflows": WORKFLOWS}}}
PEER_A = "http://agent-broker.agent-broker.svc.cluster.local:8089"


def setUpModule():
    test_broker.setUpModule()


def other_claims(**changes) -> dict:
    """The other business's trusted job (its own repository and ids)."""
    base = {"repository": OTHER_REPO, "repository_id": OTHER_ID, "repository_owner": "other-org", "repository_owner_id": OTHER_OWNER,
            "sub": f"repo:{OTHER_REPO}:environment:agent-account-1", "workflow_ref": OTHER_WORK, "job_workflow_ref": OTHER_WORK}
    base.update(changes)
    return claims(**base)


def other_tick(**changes) -> dict:
    base = {"sub": f"repo:{OTHER_REPO}:environment:agents", "workflow": "Tick", "event_name": "schedule", "workflow_ref": OTHER_TICK,
            "job_workflow_ref": OTHER_TICK, "environment": "agents", "run_id": "999002"}
    base.update(changes)
    return other_claims(**base)


def stamp(moment: float) -> str:
    return holds.stamp(moment)


def report(account=1, until=NOW + 3 * 3600, at=NOW - 60, by="work", run=4242) -> dict:
    return {"account": account, "until": stamp(until), "at": stamp(at), "by": by, "run": run}


class Holds(unittest.TestCase):
    def setUp(self):
        self.now = float(NOW)
        self.lines = []
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for business, own in (("example", OWN_A), ("other", OWN_B)):
            os.makedirs(os.path.join(self.dir.name, business))
            for number, value in ((1, POOL_ONE), (2, POOL_TWO), (3, own)):
                with open(os.path.join(self.dir.name, business, f"claude_{number}"), "w", encoding="ascii") as handle:
                    handle.write(value + "\n")
        self.a = self.make(CONFIG_A)
        self.b = self.make(CONFIG_B)
        # B reads A's holds port, as the lab's peer address.
        self.port_a = holds.HoldsPort(self.a.holds, log=lambda **f: None, clock=lambda: self.now)
        self.puller_b = holds.Puller(self.b.holds, (PEER_A,), self.b.hold_owners, log=lambda **f: self.lines.append(f), clock=lambda: self.now,
                                     fetch=self.fetch_a)
        self.served = None

    def make(self, config):
        settings = broker.parse_config(json.dumps(config))
        keys = broker.Jwks(Source(jwks(("key-1", KEYS["github"]))), settings.jwks_ttl_seconds, settings.jwks_max_stale_seconds,
                           settings.jwks_refetch_seconds, clock=lambda: 1000.0, log=lambda **f: None)
        return broker.Broker(settings=settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def fetch_a(self, url):
        self.assertEqual(url, PEER_A)
        if self.served is not None:
            return self.served
        status, answer = self.port_a.handle("GET", "/v1/holds", {}, "192.0.2.34")
        self.assertEqual(status, 200)
        return json.dumps(answer).encode()

    def fresh(self, make, **changes) -> str:
        """A token made now (each is used once)."""
        return sign(make(iat=int(self.now) - 5, nbf=int(self.now) - 300, exp=int(self.now) + 295, **changes))

    def report_a(self, *reports, token=None, body=None):
        body = body if body is not None else json.dumps({"schema": 1, "holds": list(reports)}).encode()
        token = token or self.fresh(tick_claims)
        return self.a.handle("POST", "/v1/holds", {"authorization": f"Bearer {token}"}, "192.0.2.30", body)

    def ticket(self, which, account=1, run="777001"):
        make = claims if which is self.a else other_claims
        env = f"agent-account-{account}"
        token = self.fresh(make, environment=env, sub=f"repo:{REPO if which is self.a else OTHER_REPO}:environment:{env}", run_id=run)
        return which.handle("POST", "/v1/ticket", {"authorization": f"Bearer {token}"}, "192.0.2.31", json.dumps({"purpose": "author"}).encode())

    def pending(self, which) -> dict:
        make = tick_claims if which is self.a else other_tick
        status, payload = which.handle("GET", "/v1/lead/pending", {"authorization": f"Bearer {self.fresh(make)}"}, "192.0.2.32")
        self.assertEqual(status, 200)
        return json.loads(payload)

    def held_answer(self, account, until):
        return 409, {"error": "account_held", "account": account, "until": stamp(until), "message": holds.refusal(account, until, self.now)}

    # ---------------------------------------------------------------- tests

    def test_one_report_of_one_business_stops_the_others_token_and_start(self):
        status, answer = self.report_a(report(account=1))
        self.assertEqual(status, 200)
        end = NOW + 3 * 3600 + holds.HOLD_MARGIN_SECONDS
        self.assertEqual(answer, {"schema": 1, "held": [{"account": 1, "until": stamp(end)}]})
        # Its own business: no ticket for account 1, with the words a job shows.
        self.assertEqual(self.ticket(self.a, 1), self.held_answer(1, end))
        self.assertEqual(self.held_answer(1, end)[1]["message"], "account 1 is at its limit until 11:02 UTC")
        # The other business, on the other broker, once it has read its peer.
        self.assertEqual(self.ticket(self.b, 1)[0], 200, "not before the peer's holds are read")
        self.puller_b.pull_once()
        self.assertEqual(self.ticket(self.b, 1, run="777002"), self.held_answer(1, end))
        # Its tick is told, so its planner never starts work on it.
        self.assertEqual(self.pending(self.b)["holds"], [{"account": 1, "until": stamp(end)}])
        self.assertEqual(self.pending(self.a)["holds"], [{"account": 1, "until": stamp(end)}])
        # The other accounts are untouched.
        self.assertEqual(self.ticket(self.b, 2, run="777003")[0], 200)
        # Logged: the hold, the peer's hold learned, each refusal; never a token.
        recorded = [l for l in self.lines if l.get("event") == "hold" and l.get("decision") == "recorded"]
        self.assertEqual([(l["business"], l["account"], l["until"], l["by"], l["run_id"]) for l in recorded], [("example", 1, stamp(end), "work", "4242")])
        learned = [l for l in self.lines if l.get("event") == "hold" and l.get("decision") == "learned"]
        self.assertEqual([(l["business"], l["account"], l["peer"]) for l in learned], [("other", 1, PEER_A)])
        held = [l for l in self.lines if l.get("event") == "ticket" and l.get("decision") == "held"]
        self.assertEqual([(l["business"], l["account"], l["reason"]) for l in held], [("example", 1, "account_held"), ("other", 1, "account_held")])
        text = json.dumps(self.lines) + json.dumps(self.a.holds.snapshot(self.now)) + json.dumps(self.port_a.handle("GET", "/v1/holds", {}, "")[1])
        for token in (POOL_ONE, POOL_TWO, OWN_A, OWN_B):
            self.assertNotIn(token, text)

    def test_healthz_names_the_held_accounts_for_a_hand_over(self):
        """ticket 1224: a work run's last job has no identity token, only the
        broker's /healthz: it names each business's held accounts by its
        control repository, numbers and ends only, so a hand-over skips them."""
        status, body = self.a.handle("GET", "/healthz", {}, "192.0.2.33")
        self.assertEqual(status, 200)
        self.assertNotIn("held", body, "no hold: the answer is as before")
        self.report_a(report(account=2))
        end = NOW + 3 * 3600 + holds.HOLD_MARGIN_SECONDS
        self.assertEqual(self.a.handle("GET", "/healthz", {}, "192.0.2.33")[1]["held"], {REPO: [{"account": 2, "until": stamp(end)}]})
        # The peer's hold, once read, on the other broker, under its own repository.
        self.puller_b.pull_once()
        self.assertEqual(self.b.handle("GET", "/healthz", {}, "192.0.2.33")[1]["held"], {OTHER_REPO: [{"account": 2, "until": stamp(end)}]})
        text = json.dumps(self.a.handle("GET", "/healthz", {}, "")[1]) + json.dumps(self.b.handle("GET", "/healthz", {}, "")[1])
        for token in (POOL_ONE, POOL_TWO, OWN_A, OWN_B):
            self.assertNotIn(token, text)
        # Ended: gone again.
        self.now = end + 1
        self.assertNotIn("held", self.a.handle("GET", "/healthz", {}, "192.0.2.33")[1])

    def test_a_ticket_made_before_the_hold_is_not_redeemed_after_it(self):
        status, body = self.ticket(self.a, 2)
        self.assertEqual(status, 200)
        self.report_a(report(account=2, until=NOW + 600, by="schedule"))
        end = NOW + 600 + holds.HOLD_MARGIN_SECONDS
        self.assertEqual(self.a.handle("POST", "/v1/redeem", {"authorization": f"Bearer {body['ticket']}"}, "192.0.2.33"), self.held_answer(2, end))
        self.assertEqual(self.held_answer(2, end)[1]["message"], "account 2 is at its limit until 08:12 UTC")

    def test_the_hold_ends_at_the_reset_and_the_margin(self):
        self.report_a(report(account=1, until=NOW + 3600))
        self.puller_b.pull_once()
        self.now = NOW + 3600 + holds.HOLD_MARGIN_SECONDS - 1
        self.assertEqual(self.ticket(self.b, 1)[0], 409, "within the margin")
        self.now = NOW + 3600 + holds.HOLD_MARGIN_SECONDS
        self.assertEqual(self.ticket(self.b, 1, run="777002")[0], 200)
        self.assertEqual(self.ticket(self.a, 1, run="777003")[0], 200)
        self.assertEqual(self.pending(self.b)["holds"], [])
        self.puller_b.pull_once()
        holds.Puller(self.a.holds, (), self.a.hold_owners, log=lambda **f: self.lines.append(f), clock=lambda: self.now).pull_once()
        self.assertEqual([(l["business"], l["account"]) for l in self.lines if l.get("event") == "hold" and l.get("decision") == "ended"], [("example", 1)])
        self.assertEqual(self.a.holds.counts(self.now), {"own": 0, "peers": 0})
        self.assertEqual(self.b.holds.counts(self.now), {"own": 0, "peers": 0})

    def test_a_weekly_limit_says_its_day_and_holds_no_longer_than_a_week_and_an_hour(self):
        self.report_a(report(account=1, until=NOW + 5 * 86400, at=NOW - 3600))
        self.assertEqual(self.ticket(self.a, 1)[1]["message"], "account 1 is at its limit until 08:02 UTC on 2027-01-20")
        # A reset more than a week and an hour after the report is not believed: no hold.
        self.report_a(report(account=1, until=NOW + 7 * 86400 + 2 * 3600, at=NOW - 60))
        self.assertEqual(self.ticket(self.a, 1, run="777002")[0], 200)

    def test_a_report_replaces_the_last_one_so_a_deleted_line_lifts_the_hold(self):
        self.report_a(report(account=1), report(account=2, by="review"))
        self.assertEqual([h["account"] for h in self.pending(self.a)["holds"]], [1, 2])
        self.report_a(report(account=2, by="review"))
        self.assertEqual([h["account"] for h in self.pending(self.a)["holds"]], [2])
        self.assertEqual(self.ticket(self.a, 1)[0], 200)
        lifted = [l for l in self.lines if l.get("event") == "hold" and l.get("decision") == "lifted"]
        self.assertEqual([(l["business"], l["account"], l["reason"]) for l in lifted], [("example", 1, "no_longer_reported")])
        # And the peer drops it at its next read.
        self.puller_b.pull_once()
        self.report_a()
        self.puller_b.pull_once()
        self.assertEqual(self.pending(self.b)["holds"], [])

    def test_a_forged_hold_is_refused(self):
        before = self.a.holds.snapshot(self.now)
        body = json.dumps({"schema": 1, "holds": [report(account=1)]}).encode()
        # Only the tick's own identity: not a work, review or schedule job, not another business's tick, not a stranger's key.
        for token in (self.fresh(claims), self.fresh(other_tick), sign(tick_claims(iat=int(self.now) - 5), key="stranger"), "not-a-token"):
            self.assertEqual(self.report_a(token=token, body=body), (403, {"error": "forbidden"}))
        # A tick's token once only.
        token = self.fresh(tick_claims, run_id="999009")
        self.assertEqual(self.report_a(token=token, body=json.dumps({"schema": 1, "holds": []}).encode())[0], 200)
        self.assertEqual(self.report_a(token=token, body=body), (403, {"error": "forbidden"}))
        self.assertEqual(self.a.holds.snapshot(self.now), before)
        # Nothing but the shape: refused whole.
        for bad in ({"schema": 1, "holds": [dict(report(), account=0)]}, {"schema": 1, "holds": [dict(report(), by="lead")]},
                    {"schema": 1, "holds": [dict(report(), extra=1)]}, {"schema": 2, "holds": []}, {"schema": 1, "holds": [report()] * 100},
                    {"schema": 1, "holds": [dict(report(), at=stamp(NOW + 3600))]}):
            self.assertEqual(self.report_a(body=json.dumps(bad).encode()), (400, {"error": "bad request"}), bad)
        self.assertEqual(self.a.holds.snapshot(self.now), before)
        # The holds' port takes nothing: it only reads.
        self.assertEqual(self.port_a.handle("POST", "/v1/holds", {}, "", body), (405, {"error": "method not allowed"}))
        self.assertEqual(self.port_a.handle("GET", "/v1/ticket", {}, ""), (404, {"error": "not found"}))
        # And the main port has no read of the holds.
        self.assertEqual(self.a.handle("GET", "/v1/holds", {}, ""), (405, {"error": "method not allowed"}))

    def test_a_peer_answer_out_of_shape_is_not_believed_and_the_last_one_is_kept(self):
        self.report_a(report(account=1))
        self.puller_b.pull_once()
        key = holds.account_key(POOL_TWO)
        for index, raw in enumerate((b"{}", b"not json", json.dumps({"schema": 1, "holds": [{"key": key, "until": stamp(NOW + 30 * 86400)}]}).encode(),
                    json.dumps({"schema": 1, "holds": [{"key": "x" * 32, "until": stamp(NOW + 60)}]}).encode())):
            self.served = raw
            self.puller_b.pull_once()
            self.assertEqual(self.ticket(self.b, 1, run=str(780000 + index))[0], 409, raw)
            self.assertEqual(self.ticket(self.b, 2, run=str(790000 + index))[0], 200, raw)
        unreadable = [l for l in self.lines if l.get("event") == "hold_peer" and l.get("decision") == "unreadable"]
        self.assertEqual(len(unreadable), 1, "said once, not every pass")

    def test_another_subscription_with_the_same_number_is_not_held(self):
        self.report_a(report(account=3))
        self.puller_b.pull_once()
        self.assertEqual(self.ticket(self.a, 3)[0], 409)
        self.assertEqual(self.ticket(self.b, 3)[0], 200, "account 3 of the other business is another subscription")
        self.assertEqual(self.pending(self.b)["holds"], [])

    def test_no_holds_change_nothing(self):
        self.puller_b.pull_once()
        self.assertEqual(self.pending(self.a)["holds"], [])
        self.assertEqual(self.pending(self.b)["holds"], [])
        status, body = self.ticket(self.a, 1)
        self.assertEqual(status, 200)
        self.assertEqual(self.a.handle("POST", "/v1/redeem", {"authorization": f"Bearer {body['ticket']}"}, ""), (200, {"token": POOL_ONE}))
        self.assertEqual(self.port_a.handle("GET", "/v1/holds", {}, ""), (200, {"schema": 1, "holds": []}))
        self.assertFalse([l for l in self.lines if l.get("event") in ("hold", "hold_peer")])
        # The gateway and review keys are never held.
        self.report_a(report(account=1))
        self.assertIsNone(self.a._held("anything", "api_key", self.now))

    def test_the_holds_survive_a_restart_in_the_state_file(self):
        self.report_a(report(account=1))
        self.puller_b.pull_once()
        snapshot = json.loads(json.dumps(self.b.holds.snapshot(self.now)))
        fresh = holds.Holds()
        self.assertEqual(fresh.restore(snapshot, self.now), 1)
        self.assertEqual(fresh.until(holds.account_key(POOL_ONE), self.now), NOW + 3 * 3600 + holds.HOLD_MARGIN_SECONDS)
        own = holds.Holds()
        self.assertEqual(own.restore(json.loads(json.dumps(self.a.holds.snapshot(self.now))), self.now), 1)
        self.assertEqual(own.own_view(self.now), self.a.holds.own_view(self.now))
        self.assertEqual(holds.Holds().restore(snapshot, NOW + 4 * 3600), 0, "what has ended is not restored")
        with self.assertRaises(ValueError):
            holds.Holds().restore({"peers": {PEER_A: {"k": NOW + 60}}}, self.now)
        self.assertIn("holds", broker.state_file(self.a, self.dir.name).stores)

    def test_peers_are_cluster_addresses(self):
        self.assertEqual(holds.parse_peers(""), ())
        self.assertEqual(holds.parse_peers(PEER_A + "/, http://agent-broker.agent-broker-northwind.svc.cluster.local:8089"),
                         (PEER_A, "http://agent-broker.agent-broker-northwind.svc.cluster.local:8089"))
        for bad in ("https://example.com", "http://user@host:8089", "http://host:8089/path", "http://host", f"{PEER_A},{PEER_A}"):
            with self.assertRaises(holds.HoldsError, msg=bad):
                holds.parse_peers(bad)


if __name__ == "__main__":
    unittest.main()
