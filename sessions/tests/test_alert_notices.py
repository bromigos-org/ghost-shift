"""Money and alert notices from every source reach the company's channel
(ticket 522; docs/events.md, "Alerts that reach the founders"; outbound.py
`event_line`): a provider's balance, quota or budget alert, the GitHub
allowance, a shift doctor's finding and a lab alarm, each as an
`event.acted` beside its `event.received`, each in fixed words of its own,
told once, a burst of them folded into one message, and no free text from
any field they carry. The shape checks and the words need no database; the
rest needs a Postgres (SESSIONS_TEST_DSN)."""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import outbound  # noqa: E402
import sources  # noqa: E402
import test_must_see as base  # noqa: E402  (as a module: its own tests run there)
from test_event_acts import acted  # noqa: E402
from test_events import event  # noqa: E402
from test_outbound import CUSTOMER, SECRET, WORDS  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
from agentlib import alertevents  # noqa: E402

ZONE = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc


def provider(delivery="p1", **fields):
    return acted("money", delivery=delivery, about="SeeGen balance", alert="balance", provider="seegen", product="image-gen", threshold=20, **fields)


def tick_events(now, tenant="bromigos", first=None, reset="2026-12-10T19:00:00Z"):
    """The tick's three: the allowance (its window ending at `reset`), a
    doctor's finding, a lab alarm (agentlib/alertevents.py), the finding and
    the alarm first seen at `first` (three hours before `now` without)."""
    allowance = alertevents.allowance_events(tenant, alertevents.allowance_record(0, reset, "planning"), now)
    seen = (first or now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    doctor = alertevents.doctor_events(tenant, {"updated_at": stamp, "findings": {"failed_runners:one": {
        "check": "failed_runners", "severity": "block", "first_seen": seen, "last_seen": stamp, "title": f"{WORDS} {CUSTOMER} {SECRET}"}}}, now)
    alarm = alertevents.alarm_events(tenant, tenant, {"lab_alarms": {"as_of": stamp, "alarms": [
        {"alarm": "BrodecMatrixDown", "severity": "critical", "since": seen, "summary": f"{WORDS} {CUSTOMER}"}]}}, now)
    return allowance + doctor + alarm


class Shape(unittest.TestCase):
    def check(self, ev):
        return sources.check_payload(ev["type"], ev["payload"], ev["session"]["anchor"], ev["source"]["key"])

    def test_each_new_act_is_one_the_store_takes(self):
        for ev in [provider()] + [e for e in tick_events(datetime.now(UTC)) if e["type"] == "event.acted"]:
            self.assertIsNone(self.check(ev), ev)
            S._payload("event.acted", ev["payload"])
        with self.assertRaises(S.Invalid):
            S._payload("event.acted", dict(provider()["payload"], alert="refund"))
        with self.assertRaises(S.Invalid):
            S._payload("event.acted", dict(provider()["payload"], severity="urgent"))

    def test_the_fixed_words(self):
        line = outbound.event_line
        self.assertEqual(line(provider()["payload"], ZONE),
                         ("money", "seegen says its balance for image-gen is low (20%): add credit before work stops."))
        self.assertEqual(line({"act": "money", "alert": "quota", "provider": "google-cloud"}, ZONE),
                         ("money", "google-cloud says its quota is nearly used: work stops when it runs out."))
        self.assertEqual(line({"act": "money", "alert": "budget", "provider": "google-cloud", "product": "NORTHWIND monthly", "threshold": 90}, ZONE),
                         ("money", "google-cloud says the budget for NORTHWIND monthly passed its threshold (90%): only a founder adds money."))
        self.assertEqual(line({"act": "money", "alert": "allowance", "remaining": 0, "resets_at": "2026-12-10T19:00:00Z"}, ZONE),
                         ("money", "The GitHub allowance is used up (0 calls left): the tick plans nothing until Thu 11:00 PST."))
        self.assertEqual(line({"act": "escalated", "alert": "finding", "check": "failed_runners", "after": 180}, ZONE),
                         ("alert", "The shift doctor's check failed runners has found trouble for 3 h, and nothing cleared it."))
        self.assertEqual(line({"act": "escalated", "alert": "alarm", "alarm": "BrodecMatrixDown", "severity": "critical", "after": 45}, ZONE),
                         ("alert", "The lab alarm BrodecMatrixDown (critical) has fired for 45 min and is not resolved. The lab did not fix it by itself."))

    def test_a_fact_the_words_do_not_take_falls_back_or_says_nothing(self):
        fallback = outbound.event_line(dict(provider()["payload"], provider="Jane Doe"), ZONE)
        self.assertEqual(fallback, ("money", outbound.event_money(provider()["payload"])), "the bus's own money words")
        self.assertIsNone(outbound.event_line({"act": "escalated", "alert": "finding", "check": f"{SECRET}"}, ZONE))
        self.assertIsNone(outbound.event_line({"act": "escalated", "alert": "alarm", "alarm": f"down for {CUSTOMER}", "severity": "critical"}, ZONE))
        self.assertNotIn(CUSTOMER, outbound.event_line(dict(provider()["payload"], product=f"plan of {CUSTOMER}"), ZONE)[1])
        self.assertIsNone(outbound.event_line({"act": "filed"}, ZONE))


class Stored(base.MustSeeTest):
    def test_a_burst_of_every_kind_is_one_message(self):
        now = datetime.now(UTC)
        receipts = self.relay([event(source="gcp-alerts", delivery="p1", kind="incident.opened", subject="incident/0.nq3x"), provider()]
                              + tick_events(now))
        self.assertEqual({r["status"] for r in receipts}, {"appended"}, receipts)
        self.maker()
        self.due_now()
        (message,) = self.company()
        got = [(i["kind"], i["line"]) for i in message["message"]["items"]]
        self.assertEqual(sorted(kind for kind, _line in got), ["alert", "alert", "money", "money"], got)
        lines = " | ".join(line for _kind, line in got)
        for words in ("seegen says its balance", "The GitHub allowance is used up", "check failed runners", "The lab alarm BrodecMatrixDown"):
            self.assertIn(words, lines)
        text = json.dumps(message)
        for never in (SECRET, CUSTOMER, WORDS):
            self.assertNotIn(never, text, "no free text from any field they carry")

    def test_each_is_told_once(self):
        # Its own deliveries: the store outlives each test of the class, and the burst above told its own.
        now, first, reset = datetime.now(UTC), datetime.now(UTC) - timedelta(hours=5), "2026-12-11T07:00:00Z"
        receipts = self.relay([provider("p-once")] + tick_events(now, first=first, reset=reset))
        self.assertEqual({r["status"] for r in receipts}, {"appended"}, receipts)
        self.maker()
        self.due_now()
        self.assertEqual(len(self.company()), 1)
        again = self.relay([provider("p-once")] + tick_events(now + timedelta(minutes=10), first=first, reset=reset))
        self.assertEqual({r["status"] for r in again}, {"duplicate"}, "the same window, finding and alarm: the same events")
        self.maker()
        self.due_now()
        self.assertEqual(self.company(), [], "told once")

    def test_refused_for_another_writer(self):
        _status, answer = self.post(tick_events(datetime.now(UTC))[:2], writer="writer_lead_bromigos")
        self.assertEqual({r["status"] for r in answer["receipts"]}, {"refused"}, answer)


for _name in [n for n in dir(base.MustSeeTest) if n.startswith("test_")]:
    if _name not in vars(Stored):
        setattr(Stored, _name, None)


if __name__ == "__main__":
    unittest.main()
