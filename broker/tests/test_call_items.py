"""What VECTOR's desk hears while the call is on (callitems.py; docs/desk.md,
"Heard in the call"): a desk's grant sends an item and the broker writes it
at once into the call's session as the store's relay; the identity must name
the desk's own run and the date a call that is on now; the same content twice
is sent once. A store from before calls, or from before `live/…` items,
refuses them exactly as those stores do, and the desk is told the store is
older. The desk's redeem also carries the business's model-gateway key."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import callitems  # noqa: E402
import test_broker  # noqa: E402
from test_broker import ACCOUNT_ONE, CONFIG, claims, sign  # noqa: E402
from test_session_grant import ANCHOR, APPEND, RELAY_TOKEN, SessionCase  # noqa: E402

TODAY = "2026-11-30"
NOW = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc).timestamp()
ITEM = {"identity": "live/7100001.1/1", "type": "action", "title": "Check the DMs every day", "owner": None, "due": None, "outward": False,
        "state": "said"}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class OlderStore:
    """The session store's relay route as each version answers a call's item
    (checked against the store's own code at each commit, 2026-11-30):
    `before_calls` is main before migration 025 (2011c2c, what the lab runs),
    `calls` is 025 without #361 (3f0bb0b), `live` takes everything."""

    def __init__(self, version: str):
        self.version, self.calls, self.keys, self.down = version, [], {}, False

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
        if self.down:
            raise broker.SessionsError("no_answer:ConnectionRefusedError")
        if headers.get("Authorization") != f"Bearer {RELAY_TOKEN}" or headers.get("Session-Tenant") != "example" or "Session-Anchor" in headers:
            return 403, json.dumps({"error": {"code": "forbidden", "message": "x"}}).encode()
        [event] = json.loads(body)["events"]
        payload = event["payload"]
        if self.version == "before_calls":
            reason = "type_not_known"
        elif payload["identity"].startswith("live/") and self.version == "calls":
            reason = "call_item_key_names_another_item"
        elif payload["state"] == "withdrawn" and self.version == "calls":
            reason = "payload.state_not_known"
        else:
            reason = None
        if reason:
            return 200, json.dumps({"schema": 1, "receipts": [{"status": "refused", "reason": reason}]}).encode()
        key = event["source"]["key"]
        status = "duplicate" if key in self.keys else "appended"
        self.keys[key] = event
        return 200, json.dumps({"schema": 1, "receipts": [{"status": status, "seq": len(self.keys)}]}).encode()


class Shapes(unittest.TestCase):
    def test_what_an_item_may_be(self):
        date, item = callitems.parse_item(json.dumps({"date": TODAY, "item": dict(ITEM, title="  Check\nthe DMs  ")}).encode())
        self.assertEqual((date, item["title"], item["ref"]), (TODAY, "Check the DMs", None))
        ok = dict(ITEM, identity="desk/7100001.1/3", type="ask", state="started", ref="app#77", rule="start")
        self.assertIsNotNone(callitems.parse_item(json.dumps({"date": TODAY, "item": ok}).encode()))
        for bad in ({"date": TODAY}, {"date": "2026-13-01", "item": ITEM}, {"date": TODAY, "item": dict(ITEM, identity="live/7100001.1/0")},
                    {"date": TODAY, "item": dict(ITEM, identity="desk/7100001.1/4")}, {"date": TODAY, "item": dict(ITEM, identity="meeting/2026-11-30/L0001")},
                    {"date": TODAY, "item": dict(ITEM, type="gossip")}, {"date": TODAY, "item": dict(ITEM, state="done")},
                    {"date": TODAY, "item": dict(ITEM, title="")}, {"date": TODAY, "item": dict(ITEM, quote="the founders' words")},
                    {"date": TODAY, "item": dict(ITEM, url="javascript:alert(1)")}, {"date": TODAY, "item": dict(ITEM, outward="yes")},
                    {"date": TODAY, "item": ITEM, "more": 1}):
            self.assertIsNone(callitems.parse_item(json.dumps(bad).encode()), bad)
        self.assertIsNone(callitems.parse_item(b"x" * (callitems.MAX_BODY_BYTES + 1)))

    def test_a_call_that_is_on_now(self):
        self.assertTrue(callitems.date_is_now("2026-11-30", NOW))
        self.assertTrue(callitems.date_is_now("2026-12-01", NOW), "an evening call in California is the next day in UTC")
        self.assertTrue(callitems.date_is_now("2026-11-29", NOW))
        self.assertFalse(callitems.date_is_now("2026-12-02", NOW))
        self.assertFalse(callitems.date_is_now("2026-11-28", NOW))

    def test_the_event_is_the_stores_shape(self):
        event = callitems.call_item_event(TODAY, dict(ITEM, ref=None), "7100001", "1", "2026-11-30T20:00:00Z")
        self.assertEqual(event["session"], {"anchor": f"call:{TODAY}", "kind": "call", "title": f"Founders' call of {TODAY}"})
        self.assertEqual((event["source"]["adapter"], event["class"], event["actor"]), ("call", "index", {"kind": "vector", "id": "desk-7100001.1"}))
        self.assertRegex(event["source"]["key"], r"^call/2026-11-30/item/live-7100001\.1-1/[0-9a-f]{64}$")
        self.assertEqual(set(event["payload"]), {"identity", "type", "title", "owner", "due", "outward", "state", "ref"})


class Routes(SessionCase):
    def setUp(self):
        super().setUp()
        self.now = NOW
        self.store_version("live")

    def store_version(self, version):
        self.relay = OlderStore(version)
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, self.relay)
        self.port.relay, self.port.items = self.broker.sessions, callitems.CallItems()

    def grant_for(self, purpose="desk", run="7100001"):
        return self.broker.ghost_sessions.grants.issue("example", run, "1", ANCHOR, self.now + 3600, self.now, purpose=purpose)

    def send(self, grant, item=None, date=TODAY):
        return self.call("POST", "/v1/session/call-item", grant, {"date": date, "item": item or ITEM})

    def test_heard_refined_and_withdrawn_in_seconds(self):
        grant = self.grant_for()
        self.assertEqual(self.send(grant), (200, {"status": "appended"}))
        [sent] = self.relay.calls
        event = sent["body"]["events"][0]
        self.assertEqual((event["type"], event["session"]["anchor"], event["payload"]["identity"]), ("call.item", f"call:{TODAY}", "live/7100001.1/1"))
        self.assertEqual(self.send(grant), (200, {"status": "duplicate"}), "the same content again")
        self.assertEqual(len(self.relay.calls), 1, "is not sent again")
        self.assertEqual(self.send(grant, dict(ITEM, title="Check the DMs every morning"))[1], {"status": "appended"}, "a refinement")
        self.assertEqual(self.send(grant, dict(ITEM, title="Check the DMs every morning", state="withdrawn"))[1], {"status": "appended"})
        self.assertEqual({c["body"]["events"][0]["payload"]["identity"] for c in self.relay.calls}, {"live/7100001.1/1"}, "one item, never two")
        text = json.dumps(self.lines)
        self.assertNotIn("Check the DMs", text, "an item is never logged")
        self.assertNotIn(RELAY_TOKEN, text)
        self.assertEqual(self.session_line()["route"], "call-item")

    def test_only_a_desks_grant_for_its_own_run_and_a_call_that_is_on(self):
        self.assertEqual(self.send(self.grant_for(purpose=""))[0], 404)
        self.assertEqual(self.send(None)[0], 403)
        grant = self.grant_for()
        self.assertEqual(self.send(grant, dict(ITEM, identity="live/7100002.1/1"))[1]["error"], "another_run")
        self.assertEqual(self.send(grant, date="2026-11-27")[1]["error"], "not_a_call_now")
        self.assertEqual(self.send(grant, dict(ITEM, quote="what Nick said"))[0], 400, "never the call's words")
        self.assertEqual(self.relay.calls, [])

    def test_a_store_from_before_calls(self):
        self.store_version("before_calls")
        grant = self.grant_for()
        self.assertEqual(self.send(grant), (200, {"status": "older_store", "reason": "type_not_known"}))
        self.assertEqual(self.send(grant, dict(ITEM, identity="desk/7100001.1/1", type="ask", state="recorded"))[1]["status"], "older_store")
        self.assertEqual(len(self.relay.calls), 1, "said once: the rest of the run sends nothing")

    def test_a_store_with_calls_but_not_live_items(self):
        self.store_version("calls")
        grant = self.grant_for()
        self.assertEqual(self.send(grant)[1], {"status": "older_store", "reason": "call_item_key_names_another_item"})
        self.assertEqual(self.send(grant, dict(ITEM, identity="live/7100001.1/2"))[1]["status"], "older_store")
        # An ask handed over is still the store's to keep.
        self.assertEqual(self.send(grant, dict(ITEM, identity="desk/7100001.1/1", type="ask", state="recorded"))[1], {"status": "appended"})
        self.assertEqual(len(self.relay.calls), 2)

    def test_the_store_away_and_the_limit(self):
        grant = self.grant_for()
        self.relay.down = True
        self.assertEqual(self.send(grant)[0], 503)
        self.relay.down = False
        self.assertEqual(self.send(grant)[1], {"status": "appended"}, "the desk's retry")
        items = self.port.items
        items._runs[("example", "7100001", "1")]["count"] = callitems.MAX_PER_RUN
        self.assertEqual(self.send(grant, dict(ITEM, state="recorded"))[0], 429)
        os.remove(self.relay_file)
        self.assertEqual(self.send(self.grant_for(run="7100003"), dict(ITEM, identity="live/7100003.1/1"))[0], 503, "no writer token")


class DeskRedeem(test_broker.Case):
    def setUp(self):
        super().setUp()
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"], **{".github/workflows/desk.yml": ["desk"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))

    def desk_ticket(self, run_id):
        desk = f"{test_broker.REPO}/.github/workflows/desk.yml@refs/heads/main"
        status, answer = self.ask(sign(claims(run_id=run_id, job_workflow_ref=desk, workflow_ref=desk)), "desk")
        self.assertEqual(status, 200, self.last())
        return answer["ticket"]

    def test_the_desk_gets_the_gateway_key_beside_its_token(self):
        self.assertEqual(self.redeem(self.desk_ticket("990001")), (200, {"token": ACCOUNT_ONE}), "no gateway key: as before")
        key = "sk-gateway-" + "e" * 32
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write(key + "\n")
        self.assertEqual(self.redeem(self.desk_ticket("990002")), (200, {"token": ACCOUNT_ONE, "gateway_key": key}))
        self.assertTrue(self.last()["gateway"])
        self.assertNotIn(key, json.dumps(self.lines))


if __name__ == "__main__":
    unittest.main()
