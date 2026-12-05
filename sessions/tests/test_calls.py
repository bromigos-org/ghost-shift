"""Where work came from (docs/sessions.md, "Where work came from"): work a
founders' call asked for carries the origin `call` and the call's reference,
`meeting/<date>/L0123`; `GET /v1/t/{tenant}/calls/{date}` answers everything
that came out of one call, and a session's read gives the way back.

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import KEYS, MEMBER, OUTSIDER, VIEWER, DatabaseCase, fleet_event  # noqa: E402

CALL = "meeting/2026-11-29/L0165"
ITEM, OTHER = "66666666-6666-4666-8666-666666666661", "66666666-6666-4666-8666-666666666662"


def call_event(type_="ticket.filed", key="95/1", anchor=f"plane:{ITEM}", ref=CALL, payload=None, origin="call") -> dict:
    event = fleet_event(type_, key=key, anchor=anchor, payload=payload if payload is not None else {"repo": "app", "issue": 7, "source": "plane", "ref": "ACME-41"})
    event["session"]["origin"] = origin
    if ref is not None:
        event["session"]["origin_ref"] = ref
    return event


def tracker_item(native, ref, labels, group="started") -> dict:
    payload = {"tracker": "plane", "project": "ACME", "item": native, "ref": ref, "title": f"Item {ref}", "state": "In Progress", "group": group,
               "priority": "none", "assignees": [], "labels": labels, "url": f"https://plane.example/bromigos/browse/{ref}/", "pass": "p1"}
    record = {k: v for k, v in payload.items() if k != "pass"}
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return {"type": "tracker.item", "session": {"anchor": "tracker:plane/ACME", "kind": "tracker", "title": "Tracker ACME"},
            "occurred_at": "2026-11-29T20:00:00Z", "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "tracker", "key": f"tracker/plane/ACME/item/{native}/{digest}"}, "class": "index", "payload": payload}


# ------------------------------------------------------------------ no database

class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        self.relay = S.Writer("broker", "relay", "/w", ("bromigos",))

    def refused(self, raw, writer=None) -> str:
        with self.assertRaises(S.Invalid) as caught:
            S.check_event(raw, self.tenant, writer or self.relay)
        return caught.exception.reason

    def test_the_relay_sends_a_call_and_its_reference(self):
        found = S.check_event(call_event(), self.tenant, self.relay)
        self.assertEqual((found.origin, found.origin_ref), ("call", CALL))
        self.assertIsNone(S.check_event(fleet_event(), self.tenant, self.relay).origin_ref)

    def test_what_is_refused(self):
        self.assertEqual(self.refused(call_event(ref=None)), "origin_ref_needs_origin_call")
        self.assertEqual(self.refused(call_event(origin="plane")), "origin_ref_needs_origin_call")
        for bad in ("meeting/2026-11-29/165", "meeting/2026-11-29/L0165/x", "ghost/1/author/1", 7):
            self.assertEqual(self.refused(call_event(ref=bad)), "origin_ref_not_valid", bad)
        lead = S.Writer("lead", "lead", "/w", ("bromigos",))
        self.assertEqual(self.refused(call_event(anchor="lead:0123456789abcdef0123456789abcdef"), lead), "origin_ref_not_for_this_writer")

    def test_the_way_in_takes_a_date_only(self):
        self.assertTrue(S.CALL_DATE_RE.fullmatch("2026-11-29"))
        for bad in ("2026-13-01", "2026-11-29%", "2026-11-2", "meeting:2026-11-29"):
            self.assertIsNone(S.CALL_DATE_RE.fullmatch(bad), bad)


def item_event(identity=CALL, state="proposed", date="2026-11-29", **more) -> dict:
    payload = {"identity": identity, "type": "action", "title": "Check the DMs every day", "owner": None, "due": None, "outward": False,
               "state": state, "ref": None, **more}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "call.item", "session": {"anchor": f"call:{date}", "kind": "call", "title": f"Founders' call of {date}"},
            "occurred_at": "2026-11-29T20:00:00Z", "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "call", "key": f"call/{date}/item/{identity.replace('/', '-')}/{digest}"}, "class": "index", "payload": payload}


def page_event(name="pricing.html", version=1, previous=None, date="2026-11-29") -> dict:
    payload = {"name": name, "title": "Pricing options", "key": f"bromigos/900-1/{name}", "version": version, "sha256": "a" * 64, "kind": "page",
               **({"previous_sha256": previous} if previous else {})}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "call.page.made" if version == 1 else "call.page.updated",
            "session": {"anchor": f"call:{date}", "kind": "call", "title": f"Founders' call of {date}"},
            "occurred_at": "2026-11-29T20:00:00Z", "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "call", "key": f"call/{date}/page/{name}/{digest}"}, "class": "index", "payload": payload}


class CallEventsCheckTest(CheckTest):
    def test_a_calls_events_from_the_relay_alone(self):
        for event in (item_event(), item_event("desk/7100001.1/2", state="recorded", **{"type": "ask"}), page_event(), page_event(version=2, previous="b" * 64)):
            S.check_event(event, self.tenant, self.relay)

    def test_what_is_refused(self):
        import calls

        def why(event):
            return calls.check_payload(event["type"], event["payload"], event["session"]["anchor"], event["source"]["key"])

        self.assertIsNone(why(item_event()))
        wrong_day = item_event(date="2026-11-30")
        wrong_day["source"] = item_event()["source"]
        self.assertEqual(why(wrong_day), "call_key_names_another_call")
        moved = item_event()
        moved["payload"] = dict(moved["payload"], identity="meeting/2026-11-28/L0001")
        self.assertEqual(why(moved), "call_item_key_names_another_item")
        self.assertEqual(why(page_event(version=2)), "call_page_version_not_valid", "an update names the version before")
        self.assertEqual(why(item_event(state="done")), "call_item_not_valid")
        other = item_event()
        other["source"] = {"adapter": "gh-ledger", "key": "95/1"}
        self.assertEqual(self.refused(other), "call_events_need_the_call_adapter")
        lead = S.Writer("lead", "lead", "/w", ("bromigos",))
        self.refused(item_event(), lead)

    def test_an_item_heard_while_the_call_is_on(self):
        import calls

        def why(event):
            return calls.check_payload(event["type"], event["payload"], event["session"]["anchor"], event["source"]["key"])

        for event in (item_event("live/7100001.1/1", state="said"), item_event("live/7100001.1/12", state="withdrawn"),
                      item_event("live/7100001.1/9999", state="recorded", ref="app#77")):
            S.check_event(event, self.tenant, self.relay)
            self.assertIsNone(why(event))
        for bad in ("live/7100001.1/0", "live/7100001.1/10000", "live/7100001/1", "live/x.1/1", "live/7100001.1/1/2"):
            self.assertEqual(why(item_event(bad, state="said")), "call_item_key_names_another_item", bad)
        self.assertEqual(why(item_event(state="taken_back")), "call_item_not_valid")


# ------------------------------------------------------------------ the database

class CallTest(DatabaseCase):
    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def test_the_work_keeps_its_call_and_a_session_read_shows_the_way_back(self):
        [receipt] = self.receipts([call_event()])
        self.assertEqual(receipt["status"], "appended", receipt)
        status, found = self.get(f"/v1/t/bromigos/sessions/{receipt['session_id']}")
        self.assertEqual(status, 200, found)
        self.assertEqual((found["work"]["origin"], found["work"]["origin_ref"]), ("call", CALL))

    def test_work_opened_by_an_older_tick_learns_its_call_from_a_resend(self):
        older = call_event(key="95/2", anchor=f"plane:{OTHER}", ref=None, origin="plane")
        [first] = self.receipts([older])
        status, found = self.get(f"/v1/t/bromigos/sessions/{first['session_id']}")
        self.assertEqual((found["work"]["origin"], found["work"]["origin_ref"]), ("plane", None))
        # The same record, now with its call: a duplicate, and the work learns it.
        [again] = self.receipts([call_event(key="95/2", anchor=f"plane:{OTHER}", ref="meeting/2026-11-29/L0200")])
        self.assertEqual(again["status"], "duplicate", again)
        status, found = self.get(f"/v1/t/bromigos/sessions/{first['session_id']}")
        self.assertEqual((found["work"]["origin"], found["work"]["origin_ref"]), ("call", "meeting/2026-11-29/L0200"))
        # A reference it has stays.
        self.receipts([call_event(type_="attempt.started", key="95/3", anchor=f"plane:{OTHER}", ref="meeting/2026-11-29/L0999",
                                  payload={"repo": "app", "issue": 7, "mode": "new", "run_id": 556})])
        status, found = self.get(f"/v1/t/bromigos/sessions/{first['session_id']}")
        self.assertEqual(found["work"]["origin_ref"], "meeting/2026-11-29/L0200")

    def test_what_came_out_of_a_call(self):
        self.receipts([tracker_item(ITEM, "ACME-41", ["meeting:2026-11-29", "agent-filed"]),
                       tracker_item("66666666-6666-4666-8666-666666666663", "ACME-42", ["meeting:2026-11-29"], group="backlog"),
                       tracker_item("66666666-6666-4666-8666-666666666664", "ACME-43", ["meeting:2026-11-28"])])
        [filed] = self.receipts([call_event(key="95/10")])
        self.receipts([call_event(type_="pr.opened", key="pr/42/9/opened",
                                  payload={"repo": "app", "issue": 7, "pr": 9, "display": "bromigos-org/app#9", "title": "Check the DMs",
                                           "url": "https://github.com/bromigos-org/app/pull/9"})
                       | {"source": {"adapter": "gh-pr", "key": "pr/42/9/opened"}}])
        status, answer = self.get("/v1/t/bromigos/calls/2026-11-29")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["call"], {"date": "2026-11-29", "label": "meeting:2026-11-29", "company": "bromigos",
                                          "session_id": ids.session_id(ids.tenant_id("bromigos"), "call:2026-11-29")})
        self.assertEqual(sorted(i["ref"] for i in answer["items"]), ["ACME-41", "ACME-42"], "only that call's items")
        joined = next(i for i in answer["items"] if i["ref"] == "ACME-41")
        self.assertEqual(joined["session_id"], filed["session_id"])
        self.assertIsNone(next(i for i in answer["items"] if i["ref"] == "ACME-42")["session_id"], "not started")
        [work] = [w for w in answer["work"] if w["session_id"] == filed["session_id"]]
        self.assertEqual(work["origin"], {"kind": "call", "ref": CALL, "line": 165})
        self.assertEqual(work["pull_request"]["state"], "open")
        self.assertEqual(work["pull_request"]["display"], "bromigos-org/app#9")
        self.assertNotIn("goal_quote", json.dumps(answer), "the call's words stay in the tracker")
        # Another day's call has none of it.
        status, other = self.get("/v1/t/bromigos/calls/2026-11-30")
        self.assertEqual((status, other["items"], other["work"]), (200, [], []))

    def test_what_was_said_and_made_in_the_call(self):
        receipts = self.receipts([item_event(), item_event(state="started", ref="app#77"), item_event("meeting/2026-11-29/L0200", state="said"),
                                  page_event(), page_event(version=2, previous="a" * 64)])
        self.assertEqual([r["status"] for r in receipts], ["appended"] * 5, receipts)
        status, answer = self.get("/v1/t/bromigos/calls/2026-11-29")
        said = {i["identity"]: i for i in answer["said"]}
        self.assertEqual((said[CALL]["state"], said[CALL]["ref"]), ("started", "app#77"), "each item as its latest event says")
        self.assertEqual(said["meeting/2026-11-29/L0200"]["state"], "said")
        [page] = answer["pages"]
        self.assertEqual((page["name"], page["version"], [v["version"] for v in page["versions"]]), ("pricing.html", 2, [1, 2]))
        status, listed = self.get("/v1/t/bromigos/sessions")
        self.assertNotIn("call", {row["kind"] for row in listed["sessions"]}, "a call's own session is not work")
        status, viewer = self.get("/v1/t/bromigos/calls/2026-11-29", token=KEYS.token(sub=VIEWER))
        self.assertEqual(len(viewer["said"]), 2, "metadata only, so a viewer sees it too")

    def test_items_heard_while_the_call_is_on(self):
        # Its own day, so the other tests' items on the 29th are not counted here.
        day = "2026-11-26"
        refined = {"title": "Check the DMs every morning"}
        heard = [item_event("live/7100001.1/10", state="said", date=day, **{"title": "Check the DMs"}),
                 item_event("live/7100001.1/9", state="said", date=day),
                 item_event("live/7100001.1/10", state="said", date=day, **refined),
                 item_event("live/7100001.1/10", state="recorded", date=day, **refined),
                 item_event("live/7100001.1/9", state="withdrawn", date=day),
                 item_event("desk/7100001.1/1", state="recorded", date=day, **{"type": "ask"}),
                 item_event(f"meeting/{day}/L0200", state="said", date=day)]
        self.assertEqual([r["status"] for r in self.receipts(heard)], ["appended"] * 7)
        status, answer = self.get(f"/v1/t/bromigos/calls/{day}")
        self.assertEqual([i["identity"] for i in answer["said"]],
                         [f"meeting/{day}/L0200", "desk/7100001.1/1", "live/7100001.1/9", "live/7100001.1/10"], "one row each, in order")
        said = {i["identity"]: i for i in answer["said"]}
        self.assertEqual((said["live/7100001.1/10"]["title"], said["live/7100001.1/10"]["state"]), ("Check the DMs every morning", "recorded"),
                         "a refinement corrects the item, never a second one")
        self.assertEqual(said["live/7100001.1/9"]["state"], "withdrawn")

    def test_who_may_read_it(self):
        self.assertEqual(self.get("/v1/t/bromigos/calls/2026-11-29", token=KEYS.token(sub=MEMBER))[0], 200)
        self.assertEqual(self.get("/v1/t/bromigos/calls/2026-11-29", token=KEYS.token(sub=VIEWER))[0], 200)
        self.assertEqual(self.get("/v1/t/bromigos/calls/2026-11-29", token=KEYS.token(sub=OUTSIDER))[0], 404, "another company's member")
        self.assertEqual(self.get("/v1/t/bromigos/calls/2026-11-29?x=1")[0], 400)
        self.assertEqual(self.get("/v1/t/bromigos/calls/2026-13-01")[0], 400)

    def test_nothing_crosses_companies(self):
        [mine] = self.receipts([call_event(key="95/20", anchor="plane:66666666-6666-4666-8666-666666666665", ref="meeting/2026-11-27/L0001")])
        status, theirs = self.get("/v1/t/example-co/calls/2026-11-27", token=KEYS.token(sub=OUTSIDER))
        self.assertEqual((status, theirs["work"]), (200, []))
        status, ours = self.get("/v1/t/bromigos/calls/2026-11-27")
        self.assertEqual([w["session_id"] for w in ours["work"]], [mine["session_id"]])


if __name__ == "__main__":
    unittest.main()
