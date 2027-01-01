"""The founders' own items from calls (sessions/founderitems.py;
docs/sessions.md, "The founders' own items"): after a call that
gave two founders an item each, both are on the company's page with their due
days, and the one due tomorrow is reminded of, once, to the person it belongs
to and nowhere outside BRODEC. Synthetic data only."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import founderitems as F  # noqa: E402
import test_sessions as T  # noqa: E402
import test_outbound as O  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER, DatabaseCase  # noqa: E402
from test_tracker import PT, event, ghost, item, nick  # noqa: E402

UTC = timezone.utc
CALL = "meeting:2026-12-01"
NATIVE = "5a5a5a5a-5a5a-4a5a-8a5a-5a5a5a5a5a0"


def person(name):
    return {"kind": "person", "ghost": None, "name": name}


def at(day: int, hour: int) -> datetime:
    """`hour` o'clock in Los Angeles on that day of December (UTC-8)."""
    return datetime(2026, 12, day, hour, 0, tzinfo=timezone.utc) + (datetime(2026, 1, 1, 8) - datetime(2026, 1, 1))


def two_founders(token_dir: str) -> S.Config:
    cfg = O.out_config(token_dir)
    tenant = cfg.tenants["bromigos"]
    tenant.__dict__.update(remind_founders=True, tracker_names=tuple(dict([*tenant.tracker_names, (MEMBER, ("Sam",))]).items()))
    return cfg


class CallLabel(unittest.TestCase):
    def test_only_a_calls_label_says_a_call(self):
        self.assertEqual(F.call_of({"labels": ["ops", CALL]}), "2026-12-01")
        for labels in ([], None, ["meeting:soon"], ["meeting:2026-12-01x"], ["from:x"]):
            self.assertIsNone(F.call_of({"labels": labels}), labels)


class Switch(unittest.TestCase):
    def parse(self, **more):
        return S.parse_config(S.json.dumps({"tenants": {"bromigos": {"members": [{"sub": OWNER, "role": "owner"}], **more}}, "writers": {}})).tenants["bromigos"]

    def test_off_unless_the_configuration_says_true(self):
        self.assertFalse(self.parse().remind_founders)
        self.assertTrue(self.parse(remind_founders=True).remind_founders)
        for bad in ("yes", 1, None):
            with self.assertRaises(S.ConfigError):
                self.parse(remind_founders=bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class FounderItems(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = two_founders
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.tenant = cls.config.tenants["bromigos"]

    set_outbound = O.OutboundTest.set_outbound
    passes = 0

    def sync(self, *rows):
        """The tracker's items as the tick's newest pass lists them: (n, title, group, assignees, due, labels)."""
        type(self).passes += 1
        name = f"pass-{self.passes}"
        events = [item(NATIVE + str(n), f"ACME-{n}", title, group, who, due, pass_=name, labels=labels) for n, title, group, who, due, labels in rows]
        status, answer = self.post([*events, event("tracker.synced", {"complete": True, "items": len(events), "cycles": 0, "modules": 0, "timezone": PT}, pass_=name)])
        self.assertEqual((status, {r["status"] for r in answer["receipts"]} <= {"appended", "duplicate", "unchanged"}), (200, True), answer)

    def setUp(self):
        self.sync()                  # nothing in the tracker: the cards of the test before go
        self.look(at(1, 1))

    def look(self, when):
        S.NoticeMaker(self.config, self.pool, log=lambda **f: None, clock=lambda: when).reminders(self.tenant)

    def cards(self, sub, after=0):
        return [n for n in self.store.notices([self.tenant], {sub}, after, limit=1000)["notices"] if n["priority"] == "due"]

    def last(self):
        return max([0, *(n["notice_seq"] for sub in (OWNER, MEMBER) for n in self.cards(sub))])

    def page(self, when, sub=OWNER):
        return self.store.founder_items(self.tenant, sub, when)

    def test_a_replayed_calls_two_items_are_on_the_page_and_the_one_due_tomorrow_is_reminded_of(self):
        start = self.last()
        self.sync((1, "Write to the press contact", "unstarted", [nick()], "2026-12-04", [CALL]),
                  (2, "Read the supplier contract through", "unstarted", [person("Sam")], "2026-12-08", [CALL]),
                  (3, "Not from a call", "unstarted", [nick()], "2026-12-04", []),
                  (4, "A ghost's from the call", "unstarted", [ghost("tsarina")], "2026-12-04", [CALL]))
        self.look(at(3, 9))
        page = self.page(at(3, 9))
        self.assertEqual([(i["ref"], i["due"], i["days"], i["yours"], [o["name"] for o in i["owners"]], i["call"]) for i in page["items"]],
                         [("ACME-1", "2026-12-04", 1, True, ["Nick"], "2026-12-01"), ("ACME-2", "2026-12-08", 5, False, ["Sam"], "2026-12-01")])
        self.assertEqual((page["items"][0]["reminded"], page["items"][1]["reminded"]), ({"moment": "before", "at": "2026-12-03T17:00:00Z"}, None))
        [card] = self.cards(OWNER, start)
        self.assertEqual((card["because"], card["action"], card["deliver"]), ("Due tomorrow: Write to the press contact", "show", "banner"))
        self.assertEqual(self.cards(MEMBER, start), [], "Sam's is not due yet, and nobody hears of another's")

        # The same morning again, and a store that started again: nothing twice.
        self.look(at(3, 10))
        self.assertEqual(len(self.cards(OWNER, start)), 1)
        # The day itself: the same card says so. Late: nothing more is said, and the card stands.
        self.look(at(4, 7))
        self.assertEqual(len(self.cards(OWNER, start)), 1, "before the hour, nothing")
        self.look(at(4, 8))
        self.look(at(5, 9))
        self.assertEqual([(n["because"], n["action"]) for n in self.cards(OWNER, start)[1:]], [("Due today: Write to the press contact", "update")])
        self.assertEqual(self.page(at(5, 9))["items"][0]["days"], -1)
        # Done in the tracker: the card goes, and the page says it is done.
        self.sync((1, "Write to the press contact", "completed", [nick()], "2026-12-04", [CALL]),
                  (2, "Read the supplier contract through", "unstarted", [person("Sam")], "2026-12-08", [CALL]))
        self.look(at(5, 10))
        self.look(at(5, 11))
        self.assertEqual([n["action"] for n in self.cards(OWNER, start)[2:]], ["retract"], "once")
        page = self.page(at(5, 11))
        self.assertEqual(([(i["ref"], i["done"]) for i in page["items"]], page["open"], page["done"]), ([("ACME-2", False), ("ACME-1", True)], 1, 1))

    def test_moved_to_a_later_day_takes_the_card_back_and_reminds_again_then(self):
        start = self.last()
        self.sync((5, "Call the bank", "started", [nick()], "2026-12-11", [CALL]))
        self.look(at(10, 9))
        self.sync((5, "Call the bank", "started", [nick()], "2026-12-15", [CALL]))
        self.look(at(10, 12))
        self.look(at(14, 9))
        self.assertEqual([(n["action"], n["because"]) for n in self.cards(OWNER, start)],
                         [("show", "Due tomorrow: Call the bank"), ("retract", "Due tomorrow: Call the bank"), ("show", "Due tomorrow: Call the bank")])
        # Given to somebody else: his card goes, and the other is told of the day.
        self.sync((5, "Call the bank", "started", [person("Sam")], "2026-12-15", [CALL]))
        self.look(at(15, 9))
        self.assertEqual([n["action"] for n in self.cards(OWNER, start)][3:], ["retract"])
        self.assertEqual([n["because"] for n in self.cards(MEMBER, start)], ["Due today: Call the bank"])

    def test_it_never_leaves_brodec(self):
        self.set_outbound(OWNER, {"what": ["tags", "reserved", "lead_decided", "digest"], "cadence": "now"})
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None, clock=lambda: at(17, 9))
        maker.process(self.tenant)
        maker.outbox(self.tenant)
        maker.digests(self.tenant)
        start = self.last()
        self.sync((6, "Sign the lease", "unstarted", [nick()], "2026-12-18", [CALL]))
        maker.reminders(self.tenant)
        self.assertEqual(len(self.cards(OWNER, start)), 1)
        maker.clock = lambda: at(18, 20)          # the evening digest's time has passed
        maker.outbox(self.tenant)
        maker.digests(self.tenant)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            out = conn.execute("SELECT items::text FROM notify_out WHERE tenant_id = %s", (self.tenant.id,)).fetchall()
        self.assertFalse([row for row in out if "lease" in row[0]], out)

    def test_quiet_hours_hold_it(self):
        start = self.last()
        self.set_outbound(MEMBER, None, quiet={"from": "22:00", "to": "10:00", "tz": PT})
        self.sync((7, "Review the hiring page", "unstarted", [person("Sam")], "2026-12-22", [CALL]))
        self.look(at(21, 9))
        self.assertEqual([n["deliver"] for n in self.cards(MEMBER, start)], ["held"])
        self.assertEqual(S.Clock(self.store, self.connect, log=lambda **f: None)._release(self.tenant, at(21, 11)), 1)
        self.assertEqual([(n["deliver"], n["because"]) for n in self.cards(MEMBER, start)][1:], [("banner", "Due tomorrow: Review the hiring page")])
        self.set_outbound(MEMBER, None)

    def test_a_company_that_did_not_turn_it_on_is_told_nothing(self):
        """An app from before `due` drops it without a word, so nothing is written, and nothing recorded, until it is turned on."""
        start = self.last()
        self.sync((10, "Order the signs", "unstarted", [nick()], "2026-12-26", [CALL]))
        self.tenant.__dict__["remind_founders"] = False
        try:
            self.look(at(25, 9))
            page = self.page(at(25, 9))
            self.assertEqual((self.cards(OWNER, start), page["remind_hour"], page["items"][0]["reminded"]), ([], None, None))
            self.tenant.__dict__["remind_founders"] = True
            self.look(at(25, 10))
            self.assertEqual([n["because"] for n in self.cards(OWNER, start)], ["Due tomorrow: Order the signs"], "turned on: told that same day")
            self.tenant.__dict__["remind_founders"] = False
            self.look(at(25, 11))
            self.assertEqual([n["action"] for n in self.cards(OWNER, start)], ["show", "retract"], "turned off: the card is taken back")
        finally:
            self.tenant.__dict__["remind_founders"] = True

    def test_a_declined_item_and_a_proposal_are_nobodys_to_do(self):
        self.sync((8, "Given up", "cancelled", [nick()], "2026-12-29", [CALL]))
        refs = {i["ref"] for i in self.page(at(28, 9))["items"]}
        self.assertNotIn("ACME-8", refs)

    def test_who_may_read_it_and_that_no_account_id_is_in_it(self):
        def ask(sub):
            return self.get("/v1/t/bromigos/founder-items", token=KEYS.token(sub=sub))
        self.sync((9, "Pay the invoice", "unstarted", [nick()], "2026-12-30", [CALL]))
        status, answer = ask(MEMBER)[:2]
        self.assertEqual((status, answer["company"], answer["remind_hour"]), (200, "bromigos", 8))
        self.assertNotIn(OWNER, str(answer))
        self.assertTrue(all(o["person_id"] and o["name"] for i in answer["items"] for o in i["owners"]))
        self.assertEqual(ask(VIEWER)[0], 404, "a viewer has no items here")
        self.assertIn(ask(OUTSIDER)[0], (403, 404))
        self.assertEqual(self.get("/v1/t/bromigos/founder-items?x=1", token=KEYS.token(sub=OWNER))[0], 400)


if __name__ == "__main__":
    unittest.main()
