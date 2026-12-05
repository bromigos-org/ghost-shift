"""The event bus's alerting policies, wired by the system (eventsetup.py;
docs/events.md, "What the system sets up"; EXAMPLE-1188): with the topic,
subscription and channel that `bromigos connect gcloud` made, every enabled
alerting policy gets the channel and a kind, through the company's own
identity and only with what it already holds; it never creates, deletes or
overwrites what a person set, waits while connect has not made its part,
and leaves a project its own infrastructure as code manages alone. Against
a stand-in Google."""

from __future__ import annotations

import json
import os
import sys
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import eventsetup  # noqa: E402
import relay  # noqa: E402

PROJECT = "acme-prod"
TOPIC, SUB = f"projects/{PROJECT}/topics/acme-agent-alerts", f"projects/{PROJECT}/subscriptions/acme-agent-alerts-lab"
MTOPIC, MSUB = f"projects/{PROJECT}/topics/acme-agents-mail", f"projects/{PROJECT}/subscriptions/acme-agents-mail-lab"
CHANNEL = f"projects/{PROJECT}/notificationChannels/901"
ALERTS = {"name": "gcp-alerts", "kind": "pubsub", "arrives": "held", "setup": True, "topic": TOPIC, "subscription": SUB,
          "facts": {"repo": {"from": "policy", "map": {"*": "ops"}}}, "rules": [{"when": {"type": "incident.opened"}, "then": ["ticket"]}]}
MAIL = {"name": "agents-mail", "kind": "gmail", "arrives": "held", "setup": True, "topic": MTOPIC, "subscription": MSUB, "mailbox": "default",
        "rules": [{"when": {"facts": {"kind": "vendor-notice"}}, "then": ["brief"]}]}


def policy(number, name, filter_="", labels=None, channels=None, enabled=True):
    return {"name": f"projects/{PROJECT}/alertPolicies/{number}", "displayName": name, "enabled": enabled, "userLabels": labels or {},
            "notificationChannels": channels or [], "conditions": [{"displayName": name, "conditionThreshold": {"filter": filter_}}]}


class Google:
    """Pub/Sub's and Cloud Monitoring's REST, as the setup calls them: what
    connect made is there; the identity may read and update policies only."""

    def __init__(self, policies=(), made=(TOPIC, SUB, MTOPIC, MSUB), channel=True):
        self.made = set(made)
        self.channels = [{"name": CHANNEL, "type": "pubsub", "labels": {"topic": TOPIC}}] if channel else []
        self.policies = {p["name"]: json.loads(json.dumps(p)) for p in policies}
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        parts = urlsplit(url)
        path = parts.path.split("/v1/", 1)[-1].split("/v3/", 1)[-1]
        self.calls.append((method, path))
        assert headers["Authorization"] == "Bearer ya29.cloud", "the company's own identity"
        if path.endswith("/notificationChannels") and method == "GET":
            return 200, json.dumps({"notificationChannels": self.channels}).encode()
        if path.endswith("/alertPolicies") and method == "GET":
            return 200, json.dumps({"alertPolicies": list(self.policies.values())}).encode()
        if "/alertPolicies/" in path and method == "PATCH":
            data = json.loads(body)
            for field in parse_qs(parts.query)["updateMask"][0].split(","):
                self.policies[path][field] = data[field]
            return 200, json.dumps(self.policies[path]).encode()
        if method == "GET":
            return (200, b"{}") if path in self.made else (404, b"{}")
        return 403, b'{"error": {"status": "PERMISSION_DENIED"}}'


class Broker:
    def __init__(self):
        self.lines = []

    def log(self, **fields):
        self.lines.append(fields)


def setup(google, *sources, managed="lab"):
    cfg = relay.parse_events_config(json.dumps({"relay": "", "businesses": {"acme": {"sources": list(sources)}}}), {"acme"})
    site = SimpleNamespace(project=PROJECT, project_number="123456789012", managed=managed)
    return eventsetup.EventSetup(Broker(), cfg, lambda b: site, lambda b, scopes: "ya29.cloud", http=google)


class Wire(unittest.TestCase):
    def test_every_enabled_policy_gets_the_channel_and_a_kind(self):
        google = Google([policy(1, "api 5xx", 'metric.type="run.googleapis.com/request_count" metric.label.response_code_class="5xx"'),
                         policy(2, "nightly job failed", 'metric.type="run.googleapis.com/job/completed_execution_count" result="failed"'),
                         policy(3, "SeeGen balance low", 'metric.type="custom.googleapis.com/balance"', channels=[f"projects/{PROJECT}/notificationChannels/5"]),
                         policy(4, "disk", 'metric.type="compute.googleapis.com/disk"', labels={"kind": "crashloop"}),
                         policy(5, "noisy", "x", labels={"events": "off"}),
                         policy(6, "old", "x", enabled=False)])
        job = setup(google, ALERTS)
        self.assertEqual(job.run_once(), {"acme/gcp-alerts": "done"})
        policies = {name.rsplit("/", 1)[-1]: p for name, p in google.policies.items()}
        self.assertEqual({n: p["userLabels"].get("kind") for n, p in policies.items()},
                         {"1": "bad-deploy", "2": "job-failed", "3": "money", "4": "crashloop", "5": None, "6": None})
        self.assertEqual([n for n, p in policies.items() if CHANNEL in p["notificationChannels"]], ["1", "2", "3", "4"])
        self.assertIn(f"projects/{PROJECT}/notificationChannels/5", policies["3"]["notificationChannels"], "its other channels stay")
        self.assertEqual(job.broker.lines[-1]["made"], ["channel on 4 policies", "kind on 3 policies"])

    def test_it_never_creates_grants_or_deletes(self):
        google = Google([policy(1, "api 5xx", "run.googleapis.com/request_count")])
        job = setup(google, ALERTS, MAIL)
        job.run_once()
        job.run_once()
        verbs = {(m, p.rsplit("/", 1)[0].rsplit("/", 1)[-1]) for m, p in google.calls if m != "GET"}
        self.assertEqual(verbs, {("PATCH", "alertPolicies")}, "only an alerting policy is ever changed")
        self.assertEqual(sum(1 for m, _p in google.calls if m == "PATCH"), 1, "a second pass changes nothing")
        self.assertFalse(set(eventsetup.PERMISSIONS) - {"pubsub.topics.get", "pubsub.subscriptions.get", "monitoring.notificationChannels.list",
                                                        "monitoring.alertPolicies.list", "monitoring.alertPolicies.update"})

    def test_it_waits_for_what_connect_makes(self):
        for google, words in ((Google(made=()), "the topic is not made yet"), (Google(made=(TOPIC,)), "the subscription is not made yet"),
                              (Google(channel=False), "no Pub/Sub notification channel")):
            result = setup(google, ALERTS).run_once()["acme/gcp-alerts"]
            self.assertTrue(result.startswith("waiting: ") and words in result, result)
            self.assertIn("bromigos connect gcloud", result)
            self.assertFalse([c for c in google.calls if c[0] != "GET"])

    def test_the_mail_source_is_only_checked(self):
        google = Google()
        self.assertEqual(setup(google, ALERTS, MAIL).run_once()["acme/agents-mail"], "done")

    def test_a_project_its_own_code_manages_is_left_alone(self):
        google = Google()
        self.assertEqual(setup(google, ALERTS, managed="external").run_once(),
                         {"acme/gcp-alerts": "skipped: the company's own infrastructure as code wires these"})
        self.assertEqual(google.calls, [])

    def test_only_in_the_companys_own_project(self):
        other = dict(ALERTS, topic="projects/other-prod/topics/acme-agent-alerts", subscription="projects/other-prod/subscriptions/acme-agent-alerts-lab")
        self.assertIn("the company's own project", setup(Google(), other).run_once()["acme/gcp-alerts"])

    def test_google_refusing_is_said_and_the_next_hour_tries_again(self):
        def refusing(method, url, headers, body, timeout):
            return 403, b'{"error": {"status": "PERMISSION_DENIED"}}'
        self.assertEqual(setup(refusing, ALERTS).run_once()["acme/gcp-alerts"], "failed: topic: Google answered 403 reading it")


class Kinds(unittest.TestCase):
    def test_classified_from_what_the_conditions_watch(self):
        for name, filter_, kind in (("x", "run.googleapis.com/request_latencies", "bad-deploy"),
                                    ("x", 'resource.type="cloud_scheduler_job" severity>=ERROR', "scheduler-failed"),
                                    ("Container restarts", "kubernetes.io/container/restart_count", "crashloop"),
                                    ("Monthly budget", "", "money"),
                                    ("Uptime", "monitoring.googleapis.com/uptime_check/check_passed", "")):
            self.assertEqual(eventsetup.classify(policy(1, name, filter_)), kind, (name, filter_))


class Registry(unittest.TestCase):
    def parse(self, source):
        return relay.parse_events_config(json.dumps({"relay": "", "businesses": {"acme": {"sources": [source]}}}), {"acme"})

    def test_setup_names_a_topic_and_subscription_in_one_project(self):
        self.assertTrue(self.parse(ALERTS).businesses["acme"]["gcp-alerts"].setup)
        for bad, words in ((dict(ALERTS, topic="t"), "topic"), (dict(ALERTS, setup="yes"), "setup"),
                           (dict(ALERTS, topic="projects/other-prod/topics/acme-agent-alerts"), "one project"),
                           ({k: v for k, v in ALERTS.items() if k != "setup"}, "topic too unless")):
            with self.assertRaises(relay.EventsConfigError) as caught:
                self.parse(bad)
            self.assertIn(words, str(caught.exception), bad)


if __name__ == "__main__":
    unittest.main()
