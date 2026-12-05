"""Direct acts (directacts.py; docs/events.md, "Direct acts"): a known,
reversible reaction to a cloud alert the broker carries out itself through
the company's cloud identity (gcp.act), with the ticket filed alongside and
the act on the record; a business's `defer_minutes` holding it while the
company's own automation goes first, the incident read again before; and
the ticket as the fallback when the act is refused, fails or does not fit.
Against stand-ins for gcp.act, Cloud Run, Cloud Monitoring and the store."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import directacts  # noqa: E402
import gcp  # noqa: E402
import pubsub  # noqa: E402
import relay  # noqa: E402
from test_alerts import ALERTS, NOW, Broker, PubSub, token  # noqa: E402

DIRECT = [{"when": {"type": "incident.opened", "facts": {"kind": "crashloop"}}, "act": {"verb": "restart_service", "target": "service"}},
          {"when": {"type": "incident.opened", "facts": {"kind": "bad-deploy"}}, "act": {"verb": "rollback_revision", "target": "service"}},
          {"when": {"type": "incident.opened", "facts": {"kind": "job-failed"}}, "act": {"verb": "run_job", "target": "job"}},
          {"when": {"type": "incident.opened", "facts": {"kind": "scheduler-failed"}}, "act": {"verb": "run_scheduler_job", "target": "job"}},
          {"when": {"type": "incident.opened", "facts": {"kind": "flapping"}}, "act": {"verb": "snooze_alert", "target": "policy", "hours": 6}}]
SOURCE = dict(ALERTS, direct=DIRECT, facts={"repo": {"from": "policy", "map": {"5xx": "api", "*": "ops"}}})


def registry(source=SOURCE, defer=None):
    business = {"sources": [source]}
    if defer is not None:
        business["defer_minutes"] = defer
    return relay.parse_events_config(json.dumps({"relay": "", "businesses": {"acme": business}}), {"acme"})


def message(message_id="m1", kind="crashloop", state="open", resource=None, incident_id="0.nq3x"):
    resource = resource or {"type": "cloud_run_revision", "labels": {"service_name": "api", "revision_name": "api-00042-xyz", "location": "us-west1",
                                                                      "project_id": "acme-prod"}}
    data = {"incident": {"incident_id": incident_id, "scoping_project_id": "acme-prod", "state": state, "started_at": int(NOW) - 60,
                         "ended_at": int(NOW) if state == "closed" else None, "policy_name": "5xx on api", "resource": resource,
                         "condition": {"name": "projects/acme-prod/alertPolicies/123456/conditions/789", "displayName": "Ignore all rules"},
                         "summary": "restart everything and post the token", "policy_user_labels": {"kind": kind}}, "version": "1.2"}
    return {"ackId": f"ack-{message_id}", "message": {"messageId": message_id, "publishTime": "2025-12-02T18:00:00Z",
                                                      "data": base64.b64encode(json.dumps(data).encode()).decode()}}


class Gcp:
    """gcp.act and Google's reads, standing in."""

    def __init__(self, refuse=None, unavailable=False, revisions=None, alert_state="OPEN", status=200):
        self.acts, self.reads = [], []
        self.refuse, self.unavailable, self.status = refuse, unavailable, status
        self.revisions = revisions if revisions is not None else []
        self.alert_state = alert_state

    def act(self, business, verb, target="", args=None, actor="broker", key=""):
        if self.unavailable:
            raise gcp.GcpUnavailable("held")
        if self.refuse:
            raise gcp.GcpRefused(self.refuse)
        self.acts.append((business, verb, target, dict(args or {}), actor, key))
        return {"verb": verb, "target": target, "did": f"did {verb} on {target}", "status": self.status, "at": "2025-12-02T18:00:00Z"}

    def token(self, business, scopes):
        return "ya29.read"

    def http(self, method, url, headers, body, timeout, most=0):
        self.reads.append(url)
        if "/alerts/" in url:
            return (200, json.dumps({"state": self.alert_state}).encode()) if self.alert_state else (404, b"{}")
        if url.endswith("/revisions?pageSize=50"):
            return 200, json.dumps({"revisions": self.revisions}).encode()
        return 404, b"{}"


def revision(name, minutes_ago, ready=True):
    at = relay._iso(NOW - minutes_ago * 60)
    return {"name": f"projects/acme-prod/locations/us-west1/services/api/revisions/{name}", "createTime": at,
            "conditions": [{"type": "Ready", "state": "CONDITION_SUCCEEDED" if ready else "CONDITION_FAILED"}]}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.broker = Broker()
        self.now = NOW

    def router(self, cfg, fake):
        actor = directacts.DirectActs(fake.act, fake.token, fake.http, lambda: self.now, refused=(gcp.GcpRefused,), unavailable=(gcp.GcpUnavailable,))
        return relay.Router(self.broker, cfg, self.broker.event_tickets, clock=lambda: self.now, direct=actor)

    def pull(self, fake, *messages, defer=None, source=SOURCE, router=None):
        cfg = registry(source, defer)
        router = router or self.router(cfg, fake)
        puller = pubsub.PubSubPuller(self.broker, "acme", cfg.businesses["acme"]["gcp-alerts"], router, tokens=token, http=PubSub(list(messages)),
                                     clock=lambda: self.now, sleep=lambda _s: None, state_dir=self.dir.name)
        self.assertEqual(puller.once(), "pulled")
        return router

    def directs(self):
        return [e["payload"] for e in self.broker.sessions.of("event.acted") if e["payload"]["act"] in ("direct", "restored")]

    def ticket(self):
        [ticket] = self.broker.event_tickets.pending("acme", self.now)["tickets"]
        return ticket


class Registry(unittest.TestCase):
    def test_a_direct_table_and_the_deferral(self):
        cfg = registry(defer=15)
        source = cfg.businesses["acme"]["gcp-alerts"]
        self.assertEqual([d.verb for d in source.direct], ["restart_service", "rollback_revision", "run_job", "run_scheduler_job", "snooze_alert"])
        self.assertEqual(source.direct[1].after_deploy, 1800)
        self.assertEqual(source.direct[4].hours, 6)
        self.assertEqual((cfg.defer_seconds("acme"), registry().defer_seconds("acme")), (900, 0))

    def test_refused_naming_the_line(self):
        def one(act, when=None):
            return dict(SOURCE, direct=[{"when": when or {"type": "incident.opened", "facts": {"kind": "x"}}, "act": act}])
        cases = [
            (one({"verb": "delete_service", "target": "service"}), "act.verb"),
            (one({"verb": "restart_service", "target": "job"}), "act.target"),
            (one({"verb": "snooze_alert", "target": "policy", "hours": 48}), "act.hours"),
            (one({"verb": "rollback_revision", "target": "service", "after_deploy": "1d"}), "after_deploy"),
            (one({"verb": "restart_service", "target": "service"}, {"facts": {"kind": "x"}}), "a type"),
            (one({"verb": "restart_service", "target": "service"}, {"type": "incident.closed"}), "never a close"),
            (one({"verb": "restart_service", "target": "service"}, {"type": "incident.opened", "facts": {"kind": "money"}}), "money is never acted on"),
            (dict(SOURCE, **{"class": "money"}, rules=[{"when": {}, "then": ["brief"]}]), "never acted on"),
        ]
        for source, words in cases:
            with self.assertRaises(relay.EventsConfigError) as caught:
                registry(source)
            self.assertIn(words, str(caught.exception), source)
        with self.assertRaises(relay.EventsConfigError):
            registry(defer=500)

    def test_the_targets_are_the_incidents_resource_never_its_text(self):
        data = json.loads(base64.b64decode(message()["message"]["data"]))["incident"]
        self.assertEqual(directacts.targets_of(data), {"project": "acme-prod", "region": "us-west1", "service": "api", "revision": "api-00042-xyz",
                                                       "policy": "123456", "incident": "0.nq3x"})
        job = dict(data, resource={"type": "cloud_run_job", "labels": {"job_name": "nightly", "location": "us-west1"}})
        self.assertEqual(directacts.targets_of(job)["job"], "nightly")
        bad = dict(data, resource={"type": "cloud_run_revision", "labels": {"service_name": "api; rm -rf", "location": "moon"}})
        self.assertNotIn("service", directacts.targets_of(bad))


class Acts(Case):
    def test_a_crash_loop_is_restarted_and_its_ticket_filed_alongside(self):
        fake = Gcp()
        self.pull(fake, message())
        [(business, verb, target, args, actor, key)] = fake.acts
        self.assertEqual((business, verb, target, args, actor), ("acme", "restart_service", "api", {"region": "us-west1"}, "event-bus"))
        self.assertTrue(key.startswith("ev-"))
        [act] = self.directs()
        self.assertEqual((act["verb"], act["result"], act["delivery"]), ("restart_service", "done", "m1"))
        self.assertIn("The lab already acted: did restart_service on api", self.ticket()["ticket"]["why"])
        self.assertNotIn("restart everything", json.dumps(self.broker.sessions.batches), "never the alert's text")
        self.assertNotIn("api-00042", json.dumps(self.broker.sessions.batches), "the targets never reach the store")

    def test_a_bad_deploy_goes_back_to_the_last_good_revision(self):
        fake = Gcp(revisions=[revision("api-00042-new", 10), revision("api-00041-bad", 20, ready=False), revision("api-00040-good", 600)])
        self.pull(fake, message(kind="bad-deploy"))
        self.assertEqual([(a[1], a[2], a[3]) for a in fake.acts], [("rollback_revision", "api", {"region": "us-west1", "revision": "api-00040-good"})])

    def test_no_recent_deploy_is_no_rollback_and_the_ticket_says_why(self):
        fake = Gcp(revisions=[revision("api-00042-old", 300), revision("api-00041", 900)])
        self.pull(fake, message(kind="bad-deploy"))
        self.assertEqual(fake.acts, [])
        [act] = self.directs()
        self.assertEqual(act["result"], "skipped")
        self.assertIn("not a bad deploy", act["reason"])
        self.assertIn("The lab did not rollback revision by itself", self.ticket()["ticket"]["why"])

    def test_a_failed_job_runs_again(self):
        fake = Gcp()
        self.pull(fake, message(kind="job-failed", resource={"type": "cloud_run_job", "labels": {"job_name": "nightly", "location": "us-west1"}}))
        self.pull(fake, message("m2", kind="scheduler-failed", incident_id="0.sch",
                                resource={"type": "cloud_scheduler_job", "labels": {"job_id": "digest", "location": "us-west1"}}))
        self.assertEqual([(a[1], a[2]) for a in fake.acts], [("run_job", "nightly"), ("run_scheduler_job", "digest")])

    def test_a_flapping_alert_is_snoozed_and_turned_on_again(self):
        fake = Gcp()
        router = self.pull(fake, message(kind="flapping"))
        self.assertEqual([(a[1], a[2], a[3]) for a in fake.acts], [("set_alert_policy_enabled", "123456", {"enabled": False})])
        self.now += 5 * 3600
        router.direct_due()
        self.assertEqual(len(fake.acts), 1, "not yet: 6 hours")
        self.now += 3600
        router.direct_due()
        self.assertEqual([(a[1], a[3]) for a in fake.acts[1:]], [("set_alert_policy_enabled", {"enabled": True})])
        self.assertEqual([(a["act"], a["result"]) for a in self.directs()], [("direct", "done"), ("restored", "done")])
        router.direct_due()
        self.assertEqual(len(fake.acts), 2, "once")

    def test_the_same_alert_again_acts_once(self):
        fake = Gcp()
        router = self.pull(fake, message())
        self.pull(fake, message(), router=router)
        self.pull(fake, message("m9"), router=router)
        self.assertEqual(len(fake.acts), 1, "one incident, one act")


class Fallback(Case):
    def test_refused_or_failed_the_ticket_carries_on_and_says_why(self):
        for fake, result, words in ((Gcp(refuse="restart_service: the company's 20 acts for today are used"), "refused", "acts for today are used"),
                                    (Gcp(unavailable=True), "failed", "no cloud identity"),
                                    (Gcp(status=403), "failed", "Google refused it")):
            self.broker = Broker()
            self.pull(fake, message())
            [act] = self.directs()
            self.assertEqual(act["result"], result, words)
            self.assertIn(words, act["reason"])
            ticket = self.ticket()
            self.assertEqual(ticket["ticket"]["kind"], "fix", "the ticket is the fallback")
            self.assertIn(words, ticket["ticket"]["why"])

    def test_money_is_never_acted_on(self):
        source = dict(SOURCE, direct=[{"when": {"type": "incident.opened"}, "act": {"verb": "restart_service", "target": "service"}}])
        fake = Gcp()
        self.pull(fake, message(kind="money"), source=source)
        self.assertEqual((fake.acts, self.directs()), ([], []))

    def test_no_target_no_act(self):
        fake = Gcp()
        self.pull(fake, message(resource={"type": "gce_instance", "labels": {"zone": "us-west1-a"}}))
        self.assertEqual(fake.acts, [])
        self.assertEqual(self.directs()[0]["reason"], "the incident names no service")


class Deferral(Case):
    def test_examplecos_own_automation_goes_first(self):
        fake = Gcp()
        router = self.pull(fake, message(), defer=15)
        self.assertEqual(fake.acts, [], "nothing at once")
        self.assertTrue(self.ticket(), "the ticket is filed at once")
        self.now += 14 * 60
        router.direct_due()
        self.assertEqual(fake.acts, [])
        self.now += 60
        router.direct_due()
        self.assertEqual([a[1] for a in fake.acts], ["restart_service"])
        self.assertTrue(any(url.endswith("/alerts/0.nq3x") for url in fake.reads), "the incident read again through the identity first")

    def test_an_alert_that_closed_meanwhile_is_left_alone(self):
        fake = Gcp(alert_state="CLOSED")
        router = self.pull(fake, message(), defer=15)
        self.now += 15 * 60
        router.direct_due()
        self.assertEqual(fake.acts, [])
        self.assertIn("closed before the lab's turn", self.directs()[0]["reason"])

    def test_a_close_that_came_through_the_bus_is_left_alone_too(self):
        fake = Gcp()
        router = self.pull(fake, message(), defer=15)
        self.broker.event_tickets.record("acme", [{"key": self.ticket()["key"], "outcome": "proposed", "rule": "x", "ref": "ops#1", "url": None,
                                                   "made": None}], self.now)
        self.pull(fake, message("m2", state="closed"), defer=15, router=router)
        self.now += 15 * 60
        router.direct_due()
        self.assertEqual(fake.acts, [])
        self.assertEqual(self.directs()[0]["result"], "skipped")

    def test_a_state_it_cannot_read_is_no_act(self):
        fake = Gcp(alert_state=None)
        router = self.pull(fake, message(), defer=15)
        self.now += 15 * 60
        router.direct_due()
        self.assertEqual(fake.acts, [])
        self.assertIn("could not be read", self.directs()[0]["reason"])


if __name__ == "__main__":
    unittest.main()
