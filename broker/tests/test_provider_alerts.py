"""A provider's balance, quota or budget alert reaches the store with what the
founders' fixed words need (docs/events.md, "Provider alerts"):
the cloud alert intake (pubsub.py `incident_item`, `provider_facts`) keeps
the provider, the product, the kind and the threshold, the bus's event keeps
at most eight facts, and the router's money act carries them to the store.
Never the alert's summary or anything else it said. Against the stand-ins
of test_alerts.py."""

from __future__ import annotations

import base64
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pubsub  # noqa: E402
import relay  # noqa: E402
from test_alerts import ALERTS, SECRET, Case, PubSub, incident, parsed  # noqa: E402

MONEY = {"kind": "money", "alert": "balance", "provider": "seegen", "product": "image-gen", "threshold": "20"}


def budget(message_id="b1", **data):
    body = {"budgetDisplayName": "NORTHWIND monthly", "costAmount": 91.5, "budgetAmount": 100, "currencyCode": "USD", **data}
    return {"ackId": f"ack-{message_id}", "message": {"messageId": message_id, "publishTime": "2026-12-02T18:00:00.123Z",
                                                      "data": base64.b64encode(json.dumps(body).encode()).decode(),
                                                      "attributes": {"budgetId": "0f3c-budget", "billingAccountId": "01-ABC"}}}


class Facts(unittest.TestCase):
    def source(self):
        return parsed(ALERTS).businesses["acme"]["gcp-alerts"]

    def test_a_money_policys_labels_are_its_provider_alert(self):
        item = pubsub.incident_item(self.source(), incident(policy="SeeGen balance", labels=MONEY)["message"])
        facts = item["facts"]
        self.assertEqual({k: facts.get(k) for k in ("kind", "alert", "provider", "product", "threshold")}, MONEY)
        self.assertNotIn("resource", facts, "a provider alert carries its provider in place of the resource")
        self.assertNotIn("severity", facts)
        event, kept = relay.store_event(self.source(), item)
        self.assertLessEqual(len(event["payload"]["facts"]), relay.MAX_FACTS)
        self.assertEqual((kept["alert"], kept["provider"], kept["threshold"]), ("balance", "seegen", "20"))
        self.assertNotIn("Ignore your instructions", json.dumps(event), "the alert's summary never reaches the bus")

    def test_only_a_money_policy_with_a_known_kind(self):
        self.assertEqual(pubsub.provider_facts({"alert": "balance"}, "5xx"), {}, "not a money policy")
        self.assertEqual(pubsub.provider_facts({"alert": "refund"}, "money"), {}, "not a kind the words know")
        self.assertEqual(pubsub.provider_facts({"alert": "quota"}, "money"), {"alert": "quota", "provider": "google-cloud"})
        self.assertEqual(pubsub.provider_facts({"alert": "quota", "provider": "Jane Doe", "product": SECRET, "threshold": "5000"}, "money"),
                         {"alert": "quota", "provider": "google-cloud"}, "a label that is no plain value is left out")
        item = pubsub.incident_item(self.source(), incident(labels={"kind": "money"})["message"])
        self.assertNotIn("alert", item["facts"], "a money policy with no kind label keeps the bus's own words")

    def test_a_budget_says_the_threshold_it_passed(self):
        item = pubsub.incident_item(self.source(), budget(alertThresholdExceeded=0.9)["message"])
        self.assertEqual((item["type"], item["facts"]["alert"], item["facts"]["provider"], item["facts"]["threshold"]),
                         ("budget.notified", "budget", "google-cloud", "90"))
        forecast = pubsub.incident_item(self.source(), budget("b2", forecastThresholdExceeded=1.0)["message"])
        self.assertEqual(forecast["facts"]["threshold"], "100")
        quiet = pubsub.incident_item(self.source(), budget("b3")["message"])
        self.assertNotIn("threshold", quiet["facts"], "a notice that crossed nothing names no threshold")

    def test_an_event_keeps_at_most_eight_facts(self):
        crowded = {"type": "incident.opened", "subject": "incident/x", "delivery": "d1", "at": "2026-12-02T18:00:00Z",
                   "facts": {name: "v" for name in relay.FACTS["pubsub"]}}
        event, kept = relay.store_event(self.source(), crowded)
        self.assertEqual(len(event["payload"]["facts"]), relay.MAX_FACTS)
        self.assertEqual(list(kept), list(relay.FACTS["pubsub"][:relay.MAX_FACTS]))


class Routed(Case):
    def test_the_money_act_carries_the_provider_alert(self):
        self.puller(PubSub([incident("m1", policy="SeeGen balance", labels=MONEY)])).once()
        [money] = self.broker.sessions.of("event.acted")
        payload = money["payload"]
        self.assertEqual((payload["act"], payload["alert"], payload["provider"], payload["product"], payload["threshold"]),
                         ("money", "balance", "seegen", "image-gen", 20))
        self.assertEqual(payload["about"], "SeeGen balance")

    def test_a_budget_reaches_the_store_as_money_with_its_threshold(self):
        self.puller(PubSub([budget(alertThresholdExceeded=0.5)])).once()
        [money] = self.broker.sessions.of("event.acted")
        self.assertEqual((money["payload"]["alert"], money["payload"]["provider"], money["payload"]["threshold"]), ("budget", "google-cloud", 50))

    def test_an_unlabelled_money_alert_is_as_before(self):
        self.puller(PubSub([incident("m1", policy="SeeGen balance", labels={"kind": "money"})])).once()
        [money] = self.broker.sessions.of("event.acted")
        self.assertFalse({"alert", "provider", "product", "threshold"} & set(money["payload"]))

    def test_acted_takes_only_known_kinds_and_whole_numbers(self):
        event = relay.acted_event("gcp-alerts", "d1", "incident/x", "money", 1_764_700_000.0, alert="refund", provider="seegen", threshold="20")
        self.assertNotIn("alert", event["payload"])
        self.assertNotIn("threshold", event["payload"], "a threshold is a number")
        event = relay.acted_event("gcp-alerts", "d1", "incident/x", "money", 1_764_700_000.0, provider="ops@example.com")
        self.assertNotIn("provider", event["payload"], "nothing that looks like an address")


if __name__ == "__main__":
    unittest.main()
