"""A business's connections (docs/sessions.md, "Connections"): the account
broker's catalogue in the company's standing session `connections:lab`, the
latest list on GET /v1/connections and /v1/svc/connections, with each
Claude account's latest usage joined in. Never a value: the payload has no
field for one, and a credential-shaped string in a line is redacted.

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import connection_feed as C  # noqa: E402
import test_overview as V  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, DatabaseCase  # noqa: E402

UTC = timezone.utc
_SECONDS = iter(range(10, 59))


def entry(id_="google", group="workspace", state="connected", **more) -> dict:
    row = {"id": id_, "group": group, "name": id_.capitalize(), "provider": "google", "state": state, "as_whom": None, "since": None, "may": ["read"],
           "outward": False, "last_ok": None, "last_refused": None, "refused_reason": None, "expires_at": None, "detail": None, "needs": None,
           "connect": "oauth", "host": None, "account": None, "borrowed_from": None, "customer_data": None, "budget": None, "switches": None,
           "acts": None, "queries": None}
    row.update(more)
    return row


def synced(entries, stamp=None) -> dict:
    stamp = stamp or f"20261130T1500{next(_SECONDS):02d}Z"
    return {"type": "connections.synced", "session": {"anchor": "connections:lab", "kind": "connections", "title": "Connections"},
            "occurred_at": V.iso(datetime.now(UTC)), "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "connections", "key": f"connections/lab/{stamp}"}, "class": "index",
            "payload": {"pass": stamp, "entries": entries}}


def usage(account="1", state="resting", used=104) -> dict:
    reading = {"engine": "claude", "account": account, "label": f"Claude {account}", "state": state, "until": "2026-12-01T04:00:00Z",
               "used_pct": used, "window": "seven_day", "resets_at": "2026-12-01T04:00:00Z", "as_of": V.iso(datetime.now(UTC))}
    sha = hashlib.sha256(json.dumps(reading, sort_keys=True).encode()).hexdigest()
    return {"type": "account.usage", "session": {"anchor": "accounts:claude", "kind": "accounts", "title": "Accounts"},
            "occurred_at": V.iso(datetime.now(UTC)), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "accounts", "key": f"accounts/claude/{account}/{sha}"}, "class": "index", "payload": reading}


class StoredRowsTest(unittest.TestCase):
    """A value a founder stored that no report names (2026-12-16, the paid Gemini key the model
    gateway reads): the store shows it `stored`, "stored, not in use yet", never nothing."""

    SYNCED = __import__("datetime").datetime(2026, 12, 16, 22, 30, tzinfo=__import__("datetime").timezone.utc)

    def change(self, action, at="2026-12-16T22:00:00Z"):
        return {"at": at, "by": "sub", "connection": "tool.gemini_api", "action": action, "as_whom": None, "words": "w", "surface": "cli"}

    def test_recorded_stored_is_a_stored_row_at_once(self):
        (row,) = C.stored_rows({"tool.gemini_api": self.change("stored", "2026-12-16T22:29:00Z")}, set(), self.SYNCED)
        self.assertEqual((row["id"], row["group"], row["name"], row["state"], row["pending"]), ("tool.gemini_api", "tools", "gemini_api", "stored", False))
        self.assertIn("not in use yet", row["detail"])

    def test_connected_but_left_out_of_reports_becomes_stored(self):
        self.assertEqual(C.stored_rows({"tool.gemini_api": self.change("connected", "2026-12-16T22:25:00Z")}, set(), self.SYNCED), [],
                         "the lab may still be copying it to the broker")
        (row,) = C.stored_rows({"tool.gemini_api": self.change("connected")}, set(), self.SYNCED)
        self.assertEqual(row["state"], "stored")

    def test_a_reported_row_a_disconnect_or_another_kind_adds_nothing(self):
        self.assertEqual(C.stored_rows({"tool.gemini_api": self.change("stored")}, {"tool.gemini_api"}, self.SYNCED), [])
        self.assertEqual(C.stored_rows({"tool.gemini_api": self.change("disconnected")}, set(), self.SYNCED), [])
        self.assertEqual(C.stored_rows({"google.nick": dict(self.change("stored"), connection="google.nick")}, set(), self.SYNCED), [])


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        self.relay = S.Writer("broker", "relay", "/w", ("bromigos",))

    def refused(self, raw, writer=None) -> str:
        with self.assertRaises(S.Invalid) as caught:
            S.check_event(raw, self.tenant, writer or self.relay)
        return caught.exception.reason

    def test_accepted_and_refused(self):
        found = S.check_event(synced([entry()]), self.tenant, self.relay)
        self.assertEqual((found.kind, found.anchor), ("connections", "connections:lab"))
        self.assertIn("key_not_allowed", self.refused(synced([dict(entry(), refresh_token="1//x")])), "no field holds a value")
        self.assertIn("key_not_allowed", self.refused(synced([dict(entry(), token="x")])))
        self.assertIn("not_known", self.refused(synced([entry(state="fine")])))
        self.assertIn("not_known", self.refused(synced([entry(group="other")])))
        twice = synced([entry(), entry()])
        self.assertEqual(C.check_payload(twice["type"], twice["payload"], "connections:lab", twice["source"]["key"]), "connection_entry_twice")
        raw = synced([entry()])
        raw["session"]["anchor"], raw["session"]["kind"] = "github:1#7", "fleet_task"
        self.assertEqual(self.refused(raw), "connections_events_need_the_connections_adapter")
        raw = synced([entry()])
        raw["source"]["key"] = "connections/lab/../x"
        self.assertEqual(self.refused(raw), "source_not_for_this_writer")
        ghost = S.Writer("broker_ghosts", "ghost", "/w", ("bromigos",))
        self.assertEqual(self.refused(synced([entry()]), ghost), "type_not_for_this_writer", "the broker's relay only")
        lead = S.Writer("lead", "lead", "/w", ("bromigos",))
        self.assertNotEqual(self.refused(synced([entry()]), lead), "")

    def test_the_fleet_row(self):
        """The broker's `fleet` row: the tick's switch and when it was heard, what drives it, the
        timer, the shells' egress mode and the engine commit; nothing else, of these shapes."""
        fleet = {"enabled": True, "heard_at": "2026-11-30T18:00:00Z", "driver": "heartbeat", "timer": True, "egress": "enforce", "engine": "e" * 40}
        found = S.check_event(synced([entry("fleet", group="code", state="on", fleet=fleet)]), self.tenant, self.relay)
        self.assertEqual(found.kind, "connections")
        self.assertIn("not_known", self.refused(synced([entry("fleet", group="code", state="on", fleet=dict(fleet, egress="open"))])))
        self.assertIn("key_not_allowed", self.refused(synced([entry("fleet", group="code", state="on", fleet=dict(fleet, token="x"))])))
        # ticket 1541: the reviews waiting for their reviewers' plan to reset, each ticket and when.
        waits = [{"repo": "app", "issue": 7, "until": "2026-12-11T00:13:00Z"}]
        # Their own stamps: the shared counter (`_SECONDS`) is spent by the other files' cases.
        found = S.check_event(synced([entry("fleet", group="code", state="on", fleet=dict(fleet, review_waits=waits))], "20261130T160001Z"),
                              self.tenant, self.relay)
        self.assertEqual(found.kind, "connections")
        self.assertIn("not_a_time", self.refused(synced([entry("fleet", group="code", state="on",
                                                               fleet=dict(fleet, review_waits=[dict(waits[0], until="soon")]))], "20261130T160002Z")))
        self.assertIn("key_not_allowed", self.refused(synced([entry("fleet", group="code", state="on",
                                                                     fleet=dict(fleet, review_waits=[dict(waits[0], why="x")]))], "20261130T160003Z")))

    def test_a_google_accounts_row_says_default_and_who_may_use_it(self):
        found = S.check_event(synced([entry(), entry("google.nick", default=False, use="meeting")]), self.tenant, self.relay)
        self.assertEqual(found.kind, "connections")
        self.assertIn("not_known", self.refused(synced([entry("google.nick", use="everyone")])))
        self.assertIn("not_", self.refused(synced([entry("google.nick", default="yes")])))

    def test_a_credential_in_a_line_is_redacted(self):
        shaped = "sk-" + "ant-" + "abcdefghijklmnopqrstuvwxyz0123"     # built here: the repository holds no token-shaped text
        found = S.check_event(synced([entry(detail=f"token={shaped}")]), self.tenant, self.relay)
        self.assertNotIn(shaped[:20], json.dumps(found.payload))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ConnectionsTest(DatabaseCase):
    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return [r["status"] for r in answer["receipts"]]

    def view(self, token=None, path="/v1/connections?companies=bromigos"):
        status, answer = self.get(path, token)
        self.assertEqual(status, 200, answer)
        return answer

    def test_the_latest_list_on_every_surface(self):
        before = self.view(KEYS.token(sub=OUTSIDER), "/v1/connections?companies=example-co")["connections"][0]
        self.assertEqual((before["company"], before["entries"], before["synced_at"]), ("example-co", [], None))
        self.assertIn("hasn't reported", before["says"])
        first = [entry(), entry("mail", "mail", "not_available", connect="later"),
                 entry("claude_1", "models", "connected", account="1", provider="claude", connect="token")]
        self.assertEqual(self.receipts([synced(first)]), ["appended"])
        self.assertEqual(self.receipts([synced(first)]), ["unchanged"], "the same list from the next pass is not written again")
        got = self.view()["connections"][0]
        self.assertEqual([e["id"] for e in got["entries"]], ["google", "mail", "claude_1"], "in the catalogue's group order")
        self.assertTrue(got["can_change"], "an owner")
        self.assertFalse(got["stale"])
        changed = [entry(state="needs_signin"), first[1], first[2]]
        self.assertEqual(self.receipts([synced(changed)]), ["appended"])
        self.assertEqual(self.view()["connections"][0]["entries"][0]["state"], "needs_signin")
        # Back again: written again (a new pass), and shown.
        self.assertEqual(self.receipts([synced(first)]), ["appended"])
        self.assertEqual(self.view()["connections"][0]["entries"][0]["state"], "connected")
        # Never listed as work.
        listed = self.get("/v1/t/bromigos/sessions")[1]["sessions"]
        self.assertNotIn("connections", [s["kind"] for s in listed])

    def test_a_resting_account_is_benched_with_its_reading(self):
        self.receipts([synced([entry("claude_1", "models", account="1", provider="claude")])])
        self.receipts([usage("1")])
        row = self.view()["connections"][0]["entries"][0]
        self.assertEqual(row["state"], "benched")
        self.assertEqual((row["usage"]["used_pct"], row["usage"]["until"]), (104, "2026-12-01T04:00:00Z"))

    def test_a_member_reads_and_cannot_change(self):
        self.receipts([synced([entry()])])
        got = self.view(KEYS.token(sub=MEMBER))["connections"][0]
        self.assertFalse(got["can_change"])
        self.assertEqual(got["role"], "member")

    def test_another_company_never_sees_it(self):
        self.receipts([synced([entry(as_whom="agents@bromigos.example")])])
        status, answer = self.get("/v1/connections", KEYS.token(sub=OUTSIDER))
        self.assertEqual(status, 200)
        self.assertNotIn("bromigos", [c["company"] for c in answer["connections"]])
        self.assertNotIn("agents@", json.dumps(answer))

    def change(self, connection="google", action="connected", as_whom="agents@bromigos.example", words="A founder connected Google Workspace as agents@bromigos.example"):
        return {"type": "connection.changed", "session": {"anchor": "connections:lab", "kind": "connections", "title": "Connections"},
                "occurred_at": V.iso(datetime.now(UTC)), "actor": {"kind": "person", "id": "uid-owner-0001"},
                "source": {"adapter": "connect", "key": f"connect/{connection}/{os.urandom(16).hex()}"}, "class": "index",
                "payload": {"connection": connection, "action": action, "as_whom": as_whom, "words": words, "surface": "board"}}

    def test_a_founders_connect_is_on_the_record_and_pending_until_the_broker_reports(self):
        self.receipts([synced([entry(state="not_connected")])])
        status, answer = self.post([self.change()], writer="writer_connect")
        self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"), answer)
        got = self.view()["connections"][0]
        self.assertEqual(got["changes"][0]["words"], "A founder connected Google Workspace as agents@bromigos.example")
        google = next(e for e in got["entries"] if e["id"] == "google")
        self.assertTrue(google["pending"], "connected, and the broker hasn't reported it yet")
        self.assertEqual(google["changed"]["action"], "connected")
        # The broker reports it: no longer pending.
        self.receipts([synced([entry(as_whom="agents@bromigos.example")])])
        google = next(e for e in self.view()["connections"][0]["entries"] if e["id"] == "google")
        self.assertFalse(google["pending"])
        # A member sees the record too; the service port has no person to name.
        self.assertEqual(self.view(KEYS.token(sub=MEMBER))["connections"][0]["changes"][0]["action"], "connected")

    def test_only_the_receiver_writes_changes_and_only_there(self):
        self.assertEqual(self.post([self.change()])[1]["receipts"][0]["status"], "refused", "the relay writer may not")
        wrong = self.change()
        wrong["payload"]["connection"] = "linear"
        self.assertEqual(self.post([wrong], writer="writer_connect")[1]["receipts"][0]["status"], "refused", "the key names its connection")
        elsewhere = self.change()
        elsewhere["session"] = {"anchor": "github:1475073738#5", "kind": "fleet_task"}
        self.assertEqual(self.post([elsewhere], writer="writer_connect")[1]["receipts"][0]["status"], "refused")
        status, _ = self.post([self.change()], writer="writer_connect", tenant="example-co")
        self.assertEqual(status, 403, "its configured companies only")

    def test_the_service_port(self):
        self.receipts([synced([entry()])])
        answer = self.service.handle("GET", "/v1/svc/connections", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        self.assertEqual(answer[0], 200, answer)
        got = answer[1]["connections"][0]
        self.assertEqual((got["company"], got["can_change"], got["role"]), ("bromigos", False, None))
        self.assertEqual(self.service.handle("GET", "/v1/svc/connections", {}, "x")[0], 401)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class BorrowedTest(DatabaseCase):
    """A company that borrows the lender's Claude accounts (a database of its own: example-co's feed is set here)."""

    receipts = ConnectionsTest.receipts
    view = ConnectionsTest.view

    def test_a_borrowed_account_shows_the_lenders_newer_reading(self):
        """bromigOS #406: account 2 met its limit on the lender's runs; the borrower's own tick last read it at 60%. One
        account has one usage: the borrower's line shows the lender's newer reading (benched, until, whose), never a stale
        "60% used"; its own reading when that is the newer one; nothing else of the lender's."""
        def reading(account, state, used, at):
            event = usage(account, state, used)
            event["payload"]["as_of"] = at
            event["source"]["key"] = f"accounts/claude/{account}/{hashlib.sha256((state + at).encode()).hexdigest()}"
            return event
        lent = entry("claude_2", "models", account="2", provider="claude", connect="lab", borrowed_from="bromigos")
        self.receipts([synced([lent])], tenant="example-co")
        self.receipts([reading("2", "available", 60, "2026-12-01T10:00:00Z")], tenant="example-co")
        self.receipts([reading("2", "resting", 100, "2026-12-01T16:00:00Z"), reading("1", "available", 50, "2026-12-01T16:00:00Z")], tenant="bromigos")
        mine = self.view(KEYS.token(sub=OUTSIDER), "/v1/connections?companies=example-co")
        row = mine["connections"][0]["entries"][0]
        self.assertEqual((row["state"], row["usage"]["used_pct"], row["usage"]["until"], row["usage"]["from"]),
                         ("benched", 100, "2026-12-01T04:00:00Z", "bromigos"))
        self.assertNotIn("Claude 1", json.dumps(mine), "the lender's other accounts are never shown")
        self.assertEqual([c["company"] for c in mine["connections"]], ["example-co"])
        # the borrower's own newer reading wins: its runs used it last
        self.receipts([reading("2", "available", 20, "2026-12-08T18:00:00Z")], tenant="example-co")
        row = self.view(KEYS.token(sub=OUTSIDER), "/v1/connections?companies=example-co")["connections"][0]["entries"][0]
        self.assertEqual((row["state"], row["usage"]["used_pct"]), ("connected", 20))
        self.assertNotIn("from", row["usage"])


if __name__ == "__main__":
    unittest.main()
