"""What the event bus's router did for an alert (docs/events.md, slices 4
and 5): `event.acted`, adapter `events`, in the source's standing session,
keyed by the alert's own delivery and the act. A money alert and an alert
nothing handled in time reach the founders' channel as must-see notices, in
fixed words, once each. The shape checks need no database; the rest needs a
Postgres (SESSIONS_TEST_DSN)."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import outbound  # noqa: E402
import sources  # noqa: E402
import test_must_see as base  # noqa: E402  (as a module: its own tests run there)
from test_events import event  # noqa: E402


def acted(act="money", delivery="9001", source="gcp-alerts", subject="incident/0.nq3x", key=None, anchor=None, **fields):
    payload = {"source": source, "delivery": delivery, "subject": subject, "act": act, "at": "2026-12-02T18:04:11Z", **fields}
    return {"type": "event.acted", "session": {"anchor": anchor or f"events:{source}", "kind": "events", "title": f"Events: {source}"},
            "occurred_at": "2026-12-02T18:04:11Z", "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "events", "key": key or f"events/{source}/{delivery}/{act}"}, "class": "index", "payload": payload}


class Shape(unittest.TestCase):
    def check(self, ev):
        return sources.check_payload(ev["type"], ev["payload"], ev["session"]["anchor"], ev["source"]["key"])

    def test_a_good_act_and_its_key(self):
        self.assertIsNone(self.check(acted("filed", ref="api#77", outcome="started", rule="start_alone.fix")))
        self.assertTrue(S.SOURCE_KEYS["events"].fullmatch("events/gcp-alerts/9001/filed"))
        self.assertTrue(S.SOURCE_KEYS["events"].fullmatch("events/gcp-alerts/9001"))
        self.assertFalse(S.SOURCE_KEYS["events"].fullmatch("events/gcp-alerts/9001/deleted"))

    def test_a_direct_act_on_the_record(self):
        ev = acted("direct", verb="restart_service", result="done")
        self.assertIsNone(self.check(ev))
        self.assertEqual(S._payload("event.acted", dict(ev["payload"], reason="the company's 20 acts for today are used"))["reason"],
                         "the company's 20 acts for today are used")
        with self.assertRaises(S.Invalid):
            S._payload("event.acted", dict(ev["payload"], verb="delete_project"))
        self.assertIsNone(self.check(acted("restored", verb="snooze_alert", result="done")))

    def test_key_anchor_and_payload_name_one_act(self):
        self.assertEqual(self.check(acted(anchor="events:github")), "event_key_names_another_source")
        self.assertEqual(self.check(acted(key="events/gcp-alerts/9001/escalated")), "event_payload_names_another_act")
        self.assertEqual(self.check(acted(key="events/gcp-alerts/9002/money")), "event_payload_names_another_act")
        self.assertEqual(self.check(acted(subject="two words")), "event_subject_not_valid")
        received = event(source="gcp-alerts", delivery="9001", kind="incident.opened", subject="incident/0.nq3x", key="events/gcp-alerts/9001/money")
        self.assertEqual(sources.check_payload(received["type"], received["payload"], received["session"]["anchor"], received["source"]["key"]),
                         "event_key_names_another_source", "an alert's own event never takes an act's key")

    def test_the_relays_alone(self):
        self.assertIn("event.acted", S.PROFILES["relay"]["types"])
        for name, profile in S.PROFILES.items():
            if name != "relay":
                self.assertNotIn("event.acted", profile["types"], name)

    def test_the_fixed_words(self):
        self.assertEqual(outbound.event_money({"source": "gcp-alerts", "about": "SeeGen balance"}),
                         "A money alert came in through gcp-alerts: SeeGen balance. Nothing was done about it: only a founder adds money or credits.")
        self.assertEqual(outbound.event_money({"source": "agents-mail", "about": "billing to ops@example.com"}),
                         "A money alert came in through agents-mail: billing to [an address]. Nothing was done about it: only a founder adds money or "
                         "credits.")
        self.assertEqual(outbound.event_unhandled({"source": "gcp-alerts", "about": "5xx on /api", "after": 120}),
                         "An alert from gcp-alerts (5xx on /api) was not handled in 2 h. The lab did not fix it by itself.")
        self.assertEqual(outbound.event_unhandled({"source": "gcp-alerts", "after": 0}),
                         "An alert from gcp-alerts was not handled at all. The lab did not fix it by itself.")
        self.assertIsNone(outbound.event_money({"source": "Jane Doe"}))


class Stored(base.MustSeeTest):
    def test_a_money_alert_is_told_once_and_linked(self):
        receipts = self.relay([event(source="gcp-alerts", delivery="9001", kind="incident.opened", subject="incident/0.nq3x"),
                               acted("money", about="SeeGen balance", ref="ENG-41")])
        self.assertEqual([r["status"] for r in receipts], ["appended", "appended"])
        self.assertEqual(receipts[0]["session_id"], receipts[1]["session_id"], "the act sits beside its alert")
        self.maker()
        (message,) = self.company()
        self.assertEqual([(i["kind"], i["line"]) for i in message["message"]["items"]],
                         [("money", "A money alert came in through gcp-alerts: SeeGen balance. Nothing was done about it: only a founder adds money "
                                    "or credits.")])
        self.assertEqual(self.relay([acted("money", about="SeeGen balance", ref="ENG-41")])[0]["status"], "duplicate")
        self.maker()
        self.assertEqual(self.company(), [], "told once")

    def test_an_alert_nobody_handled_is_an_alert_and_a_filed_ticket_is_not_told(self):
        self.relay([acted("filed", delivery="9002", ref="api#77", outcome="started"), acted("escalated", delivery="9003", about="5xx on /api", after=120)])
        self.maker()
        (message,) = self.company()
        self.assertEqual([(i["kind"], i["line"]) for i in message["message"]["items"]],
                         [("alert", "An alert from gcp-alerts (5xx on /api) was not handled in 2 h. The lab did not fix it by itself.")])

    def test_an_escalation_whose_ticket_went_before_it_was_sent_is_not_told(self):
        """2026-12-14: a flood of lab alerts folded into one ticket per group; its escalations go with the tickets."""
        self.relay([acted("escalated", delivery="9005", about="GitMirrorBehind", after=0), acted("escalated", delivery="9006", about="KubeJobFailed", after=0)])
        self.relay([acted("dropped", delivery="9005", reason="regrouped")])
        self.maker()
        (message,) = self.company()
        self.assertEqual([i["line"] for i in message["message"]["items"]],
                         ["An alert from gcp-alerts (KubeJobFailed) was not handled at all. The lab did not fix it by itself."])
        self.relay([acted("escalated", delivery="9007", about="GitMirrorBehind", after=0)])
        self.relay([acted("dropped", delivery="9007", reason="regrouped")])
        self.maker()
        self.assertEqual(self.company(), [], "a message left with nothing is dropped")

    def test_refused_for_another_writer(self):
        status, answer = self.post([acted("money", delivery="9004")], writer="writer_lead_bromigos")
        self.assertEqual(answer["receipts"][0]["status"], "refused", answer)


for _name in [n for n in dir(base.MustSeeTest) if n.startswith("test_")]:
    if _name not in vars(Stored):
        setattr(Stored, _name, None)


if __name__ == "__main__":
    unittest.main()
