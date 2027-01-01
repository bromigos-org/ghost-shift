"""Each company's own Google Cloud identity through the broker (gcp.py;
docs/gcp.md): the lab's projected token exchanged at Google's STS
and IAM Credentials for a short-lived token of the company's service
account, with no key and no sign-in; gcloud read commands with a 15-minute
read-only token; acts checked field by field, capped per day, written to the
ledger before they are sent; typed reads with no customer-data path; the
doctor's view of the provider's keys.

A stand-in for Google (FakeGoogle): no real call, no real project.

    python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import gcp  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import ANCHOR, SessionCase  # noqa: E402

NOW = 1_800_000_000.0
SA = "example-lab-operator@example-prod.iam.gserviceaccount.com"
CLIENT_SA = "example-lab-reader@example-prod.iam.gserviceaccount.com"
FEDERATED = "federated-" + "f" * 40
ACCESS = "ya29.access-" + "a" * 40
VIEW = "projects/example-prod/locations/global/buckets/_Default/views/ghosts-errors"


def projected(kid="lab-key-1") -> str:
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    return part({"alg": "RS256", "kid": kid}) + "." + part({"sub": "system:serviceaccount:agent-broker:agent-broker"}) + ".c2lnbmF0dXJl"


def entry(**changes) -> dict:
    data = {"project": "example-prod", "project_number": "123456789012", "pool": "bromigos-lab", "provider": "example-broker",
            "service_account": SA, "jwks_kids": ["lab-key-1"], "gcloud": {"tokens": True},
            "billing": {"table": "example-prod.billing_export.gcp_billing_export_v1_0000"}, "reads": ["billing_costs", "edge_reads"],
            "acts": {"switch": "on", "per_day": 3, "verbs": list(gcp.WRITE_VERBS), "regions": ["us-central1"], "topics": ["bromigos-lab-events"],
                     "max_instances": 5, "max_min_instances": 1}}
    data.update(changes)
    return data


class FakeGoogle:
    """STS, IAM Credentials and the APIs, as `send` sees them."""

    def __init__(self):
        self.calls = []
        self.sts_status = 200
        self.iam_status = 200
        self.answers = {}
        self.status = {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if url == gcp.STS_URL:
            if self.sts_status != 200:
                return self.sts_status, json.dumps({"error": "invalid_grant"}).encode()
            return 200, json.dumps({"access_token": FEDERATED, "expires_in": 3600}).encode()
        if url.startswith("https://iamcredentials.googleapis.com/"):
            if self.iam_status != 200:
                return self.iam_status, b"{}"
            return 200, json.dumps({"accessToken": ACCESS, "expireTime": "2027-01-15T09:00:00Z"}).encode()
        for prefix, answer in self.answers.items():
            if url.startswith(prefix):
                return self.status.get(prefix, 200), json.dumps(answer).encode()
        return 200, json.dumps({"name": "operations/op-1"}).encode()

    def api(self):
        return [c for c in self.calls if "sts." not in c["url"] and "iamcredentials" not in c["url"]]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.token_file = os.path.join(self.dir.name, "token")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(projected())
        self.state = os.path.join(self.dir.name, "state")
        os.makedirs(self.state)
        self.now = NOW
        self.lines, self.notes = [], []
        self.fake = FakeGoogle()
        self.desk = self.make()

    def make(self, state=True, **changes):
        sites = gcp.parse_config(json.dumps({"businesses": {"example": entry(token_file=self.token_file, **changes)}}), {"example"})
        return gcp.GcpDesk(sites, state_dir=self.state if state else "", send=self.fake, clock=lambda: self.now,
                           log=lambda **f: self.lines.append(f), note=lambda b, r: self.notes.append((b, r)))


class Config(unittest.TestCase):
    def parse(self, **changes):
        return gcp.parse_config(json.dumps({"businesses": {"example": entry(**changes)}}), {"example"})

    def test_a_company_with_logs_hands_out_no_error_reporting(self):
        """Error text can carry customer data, as logs do: with logs on, the client tokens never
        reach Error Reporting; its groups are the broker's error_groups read."""
        client = "example-lab-client@example-prod.iam.gserviceaccount.com"
        with self.assertRaises(gcp.GcpConfigError):
            self.parse(logs=True, log_view=VIEW, client_service_account=client, gcloud={"tokens": True, "groups": ["run", "error-reporting"]})
        # The default groups drop it for such a company.
        self.assertNotIn("error-reporting", self.parse(logs=True, log_view=VIEW, client_service_account=client, gcloud={"tokens": True})["example"].gcloud_groups)
        self.assertIn("error-reporting", self.parse()["example"].gcloud_groups, "a company without logs keeps its default")
        site = self.parse(logs=True, log_view=VIEW, client_service_account=client, gcloud={"tokens": True, "groups": ["run", "monitoring"]},
                          reads=["run_errors", "error_groups"])["example"]
        self.assertNotIn("error-reporting", site.gcloud_groups)

    def test_a_good_configuration(self):
        site = self.parse()["example"]
        self.assertEqual(site.audience, "//iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/bromigos-lab/providers/example-broker")
        self.assertEqual(site.token_file, "/var/run/secrets/gcp/example/token")
        self.assertEqual(site.gcloud_groups, gcp.DEFAULT_GCLOUD_GROUPS)
        self.assertTrue(site.acts.switch)

    def test_a_held_company_needs_no_number_or_account_yet(self):
        sites = gcp.parse_config(json.dumps({"businesses": {"example": {"project": "example-prod", "pool": "bromigos-lab", "provider": "example-broker",
                                                                         "held": True}}}), {"example"})
        self.assertTrue(sites["example"].held)

    def test_the_example_file_parses(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "gcp.example.json"), encoding="utf-8") as handle:
            self.assertIn("example", gcp.parse_config(handle.read(), {"example"}))

    def test_bad_configurations_are_refused(self):
        bad = [
            dict(surprise=1), dict(project="Not A Project"), dict(service_account="someone@example.com"), dict(managed="ours"),
            dict(gcloud={"tokens": True, "groups": ["iam"]}), dict(gcloud={"tokens": True, "groups": ["logging"]}),
            # Logs may hold customer data: a token that leaves the broker never reads them.
            dict(logs=True, log_view=VIEW),
            dict(logs=True, log_view=VIEW, client_service_account=SA),
            dict(logs=True),
            dict(logs=True, log_view="projects/other-project/locations/global/buckets/_Default/views/x", gcloud={"tokens": False}),
            dict(reads=["run_errors"]), dict(reads=["billing_costs"], billing={}), dict(reads=["drop_tables"]),
            dict(acts={"switch": "on", "verbs": ["publish_event"]}), dict(acts={"switch": "yes"}),
            dict(acts={"switch": "on", "verbs": ["delete_project"]}), dict(acts={"switch": "on", "per_day": 501}),
            dict(token_file="relative/token"), dict(jwks_kids=["bad kid!"]),
        ]
        for changes in bad:
            with self.subTest(changes=changes), self.assertRaises(gcp.GcpConfigError):
                self.parse(**changes)
        with self.assertRaises(gcp.GcpConfigError):
            gcp.parse_config(json.dumps({"businesses": {"stranger": entry()}}), {"example"})
        # Logs with gcloud: only through another identity, without the view.
        site = self.parse(logs=True, log_view=VIEW, client_service_account=CLIENT_SA, reads=["run_errors"])["example"]
        self.assertEqual(site.client_service_account, CLIENT_SA)


class Commands(unittest.TestCase):
    site = gcp.parse_config(json.dumps({"businesses": {"example": entry()}}), {"example"})["example"]

    def test_reads_of_listed_groups_pass(self):
        for argv, want in ((["run", "services", "list", "--region", "us-central1"], ("run", "list")),
                           (["beta", "run", "revisions", "describe", "api-00001-abc", "--format=json"], ("run", "describe")),
                           (["monitoring", "policies", "list"], ("monitoring", "list")),
                           (["scheduler", "jobs", "describe", "nightly", "--location", "us-central1"], ("scheduler", "describe"))):
            self.assertEqual(gcp.check_command(argv, self.site), want)

    def test_everything_else_is_refused(self):
        for argv in (["run", "deploy", "api"], ["run", "services", "update-traffic", "api"], ["run", "services", "delete", "api"],
                     ["iam", "service-accounts", "list"], ["secrets", "versions", "access", "latest"], ["billing", "accounts", "list"],
                     ["projects", "describe", "example-prod"], ["logging", "read", "severity>=ERROR"], ["sql", "instances", "list"],
                     ["run", "services", "list", "--impersonate-service-account=x@y"], ["run", "services", "list", "--project", "other"],
                     ["run", "services", "list", "--access-token-file=/tmp/t"], ["pubsub", "subscriptions", "pull", "sub"], ["run"], [],
                     "run services list", ["run", "services", "list\n"]):
            with self.subTest(argv=argv), self.assertRaises(gcp.GcpRefused):
                gcp.check_command(argv, self.site)

    def test_logs_say_where_they_are_read(self):
        with self.assertRaises(gcp.GcpRefused) as caught:
            gcp.check_command(["logging", "read", "x"], self.site)
        self.assertIn("run_errors", caught.exception.why)


class Tokens(Case):
    def test_the_exchange_has_no_key_and_no_sign_in(self):
        token = self.desk.access_token("example", ("https://www.googleapis.com/auth/pubsub",))
        self.assertEqual(token, ACCESS)
        sts, iam = self.fake.calls
        form = urllib.parse.parse_qs(sts["body"].decode())
        self.assertEqual(form["grant_type"], ["urn:ietf:params:oauth:grant-type:token-exchange"])
        self.assertEqual(form["subject_token"], [projected()])
        self.assertEqual(form["audience"], [self.desk.sites["example"].audience])
        self.assertNotIn("Authorization", sts["headers"], "STS takes the lab's token itself, nothing else")
        self.assertEqual(iam["url"], f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{SA}:generateAccessToken")
        self.assertEqual(iam["headers"]["Authorization"], f"Bearer {FEDERATED}")
        self.assertEqual(json.loads(iam["body"]), {"scope": ["https://www.googleapis.com/auth/pubsub"], "lifetime": "3600s"})
        self.assertEqual(self.notes, [("example", None)])
        # Cached until shortly before it ends.
        self.assertEqual(self.desk.access_token("example", ("https://www.googleapis.com/auth/pubsub",)), ACCESS)
        self.assertEqual(len(self.fake.calls), 2)
        logged = json.dumps(self.lines)
        for value in (ACCESS, FEDERATED, projected()):
            self.assertNotIn(value, logged)

    def test_the_module_interface_for_bromi_484(self):
        gcp.install(None)
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            gcp.access_token("example", ("https://www.googleapis.com/auth/pubsub",))
        self.assertEqual(caught.exception.reason, "not_configured")
        gcp.install(self.desk)
        self.addCleanup(gcp.install, None)
        self.assertEqual(gcp.access_token("example", ("https://www.googleapis.com/auth/pubsub",)), ACCESS)
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            gcp.access_token("stranger", ("https://www.googleapis.com/auth/pubsub",))
        self.assertEqual(caught.exception.reason, "not_configured")

    def test_refusals_have_reasons(self):
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            self.desk.access_token("example", ("https://www.googleapis.com/auth/gmail.send",))
        self.assertEqual(caught.exception.reason, "bad_scope")
        self.fake.sts_status = 400
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            self.desk.access_token("example")
        self.assertEqual(caught.exception.reason, "sts_refused")
        self.assertIn("bromigos connect gcloud", caught.exception.say)
        self.assertEqual(self.notes[-1], ("example", "sts_refused"))
        self.fake.sts_status, self.fake.iam_status = 200, 403
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            self.desk.access_token("example")
        self.assertEqual(caught.exception.reason, "impersonation_refused")
        os.remove(self.token_file)
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            self.desk.access_token("example")
        self.assertEqual(caught.exception.reason, "no_token_file")
        held = gcp.GcpDesk(gcp.parse_config(json.dumps({"businesses": {"example": {"project": "example-prod", "pool": "bromigos-lab",
                                                                                    "provider": "example-broker", "held": True}}}), {"example"}))
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            held.access_token("example")
        self.assertEqual(caught.exception.reason, "held")

    def test_a_gcloud_token_is_read_only_short_and_for_one_read(self):
        answer = self.desk.client_token("example", ["run", "services", "list"], "run-7.1")
        self.assertEqual((answer["token"], answer["project"], answer["group"], answer["verb"]), (ACCESS, "example-prod", "run", "list"))
        iam = self.fake.calls[-1]
        self.assertEqual(json.loads(iam["body"]), {"scope": [gcp.READ_ONLY], "lifetime": "900s"})
        line = self.lines[-1]
        self.assertEqual((line["step"], line["group"], line["verb"], line["actor"]), ("client_token", "run", "list", "run-7.1"))
        with self.assertRaises(gcp.GcpRefused):
            self.desk.client_token("example", ["run", "deploy", "api"], "run-7.1")
        off = self.make(gcloud={"tokens": False})
        with self.assertRaises(gcp.GcpUnavailable) as caught:
            off.client_token("example", ["run", "services", "list"], "run-7.1")
        self.assertEqual(caught.exception.reason, "no_client_tokens")

    def test_a_company_that_reads_logs_hands_gcloud_another_identity(self):
        desk = self.make(logs=True, log_view=VIEW, client_service_account=CLIENT_SA, reads=["run_errors"])
        desk.client_token("example", ["run", "services", "list"], "run-7.1")
        self.assertIn(CLIENT_SA, self.fake.calls[-1]["url"])

    def test_the_signing_key_is_read_from_the_projected_token(self):
        self.assertEqual(self.desk.signing_kid("example"), "lab-key-1")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(projected("lab-key-2"))
        block = self.desk.observe("example")
        self.assertEqual((block["signing_kid"], block["provider_kids"], block["managed"], block["business"]),
                         ("lab-key-2", ["lab-key-1"], "lab", "example"))


class Acts(Case):
    def test_a_rollback(self):
        result = self.desk.act("example", "rollback_revision", "api", {"region": "us-central1", "revision": "api-00041-abc"}, "run-7.1", "rb-1")
        [call] = self.fake.api()
        self.assertEqual(call["method"], "PATCH")
        self.assertEqual(call["url"], "https://run.googleapis.com/v2/projects/example-prod/locations/us-central1/services/api?updateMask=traffic")
        self.assertEqual(json.loads(call["body"]), {"traffic": [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION", "revision": "api-00041-abc",
                                                                 "percent": 100}]})
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {ACCESS}")
        self.assertEqual((result["status"], result["operation"]), (200, "op-1"))
        self.assertIn("api-00041-abc", result["did"])
        with open(os.path.join(self.state, "gcp_acts.jsonl"), encoding="utf-8") as handle:
            states = [json.loads(line)["state"] for line in handle]
        self.assertEqual(states, ["sent", "done"], "in the ledger before it is sent")
        # The same key again is the same answer, never a second act.
        again = self.desk.act("example", "rollback_revision", "api", {"region": "us-central1", "revision": "api-00041-abc"}, "run-7.1", "rb-1")
        self.assertTrue(again["repeated"])
        self.assertEqual(len(self.fake.api()), 1)
        with self.assertRaises(gcp.GcpRefused):
            self.desk.act("example", "rollback_revision", "api", {"region": "us-central1", "revision": "api-00040-abc"}, "run-7.1", "rb-1")

    def test_fields_are_checked_before_anything_is_sent(self):
        bad = [
            ("rollback_revision", "api", {"region": "us-central1", "revision": "web-00001-abc"}),
            ("rollback_revision", "api", {"region": "europe-west1", "revision": "api-00001-abc"}),
            ("rollback_revision", "Api!", {"region": "us-central1", "revision": "api-00001-abc"}),
            ("shift_traffic", "api", {"region": "us-central1", "split": {"api-00001-abc": 50, "LATEST": 40}}),
            ("shift_traffic", "api", {"region": "us-central1", "split": {"web-00001-abc": 100}}),
            ("scale_service", "api", {"region": "us-central1", "min_instances": 0, "max_instances": 6}),
            ("scale_service", "api", {"region": "us-central1", "min_instances": 2, "max_instances": 5}),
            ("set_error_group_status", "grp", {"status": "GONE"}),
            ("set_alert_policy_enabled", "abc", {"enabled": False}),
            ("publish_event", "other-topic", {"data": "hello"}),
            ("publish_event", "bromigos-lab-events", {"data": "hello", "attributes": {"googx": "y"}}),
            ("run_job", "nightly", {"region": "us-central1", "extra": 1}),
        ]
        for verb, target, args in bad:
            with self.subTest(verb=verb, args=args), self.assertRaises(gcp.GcpRefused):
                self.desk.act("example", verb, target, args, "run-7.1", "k1")
        self.assertEqual(self.fake.calls, [], "nothing sent, not even a token asked")

    def test_the_hard_limits_and_infrastructure_are_never_acts(self):
        for verb in ("delete_service", "set_iam_policy", "update_budget", "read_secret", "create_service_account", "delete_project"):
            with self.subTest(verb=verb), self.assertRaises(gcp.GcpRefused) as caught:
                self.desk.act("example", verb, "x", {}, "run-7.1", "k1")
            self.assertIn("founders' decision", caught.exception.why)
        for verb in ("create_bucket", "deploy_service", "provision_database"):
            with self.subTest(verb=verb), self.assertRaises(gcp.GcpRefused) as caught:
                self.desk.act("example", verb, "x", {}, "run-7.1", "k1")
            self.assertIn("Terraform pull request", caught.exception.why)

    def test_switches_lists_and_the_day_cap(self):
        off = self.make(acts={"switch": "off", "verbs": ["run_job"]})
        with self.assertRaises(gcp.GcpRefused):
            off.act("example", "run_job", "nightly", {"region": "us-central1"})
        narrow = self.make(acts={"switch": "on", "verbs": ["run_job"]})
        with self.assertRaises(gcp.GcpRefused):
            narrow.act("example", "restart_service", "api", {"region": "us-central1"})
        for n in range(3):
            self.desk.act("example", "run_job", "nightly", {"region": "us-central1"}, "run-7.1", f"k{n}")
        with self.assertRaises(gcp.GcpRefused) as caught:
            self.desk.act("example", "run_job", "nightly", {"region": "us-central1"}, "run-7.1", "k9")
        self.assertIn("3 acts for today", caught.exception.why)
        # A restart reads the ledger back: today's acts still count.
        again = self.make()
        self.assertEqual(again.acts_today("example"), 3)
        with self.assertRaises(gcp.GcpRefused):
            again.act("example", "run_job", "nightly", {"region": "us-central1"}, "run-7.1", "k10")
        # Tomorrow: a new day.
        self.now += 86400
        self.assertEqual(again.act("example", "run_job", "nightly", {"region": "us-central1"}, "run-7.1", "k11")["status"], 200)

    def test_no_ledger_no_act(self):
        desk = self.make(state=False)
        with self.assertRaises(gcp.GcpRefused) as caught:
            desk.act("example", "run_job", "nightly", {"region": "us-central1"})
        self.assertIn("no ledger", caught.exception.why)

    def test_the_other_writes(self):
        self.fake.answers["https://run.googleapis.com/v2/projects/example-prod/locations/us-central1/services/api"] = {
            "template": {"labels": {"team": "core"}}}
        self.desk.act("example", "restart_service", "api", {"region": "us-central1"}, "run-7.1", "r1")
        get, patch = self.fake.api()
        self.assertEqual(get["method"], "GET")
        self.assertEqual(json.loads(patch["body"])["template"]["labels"]["team"], "core", "every other label stays")
        self.assertIn(gcp.RESTART_LABEL, json.loads(patch["body"])["template"]["labels"])
        self.fake.calls.clear()
        self.desk.act("example", "publish_event", "bromigos-lab-events", {"data": "deploy done", "attributes": {"kind": "deploy"}}, "run-7.1", "p1")
        [call] = self.fake.api()
        self.assertEqual(call["url"], "https://pubsub.googleapis.com/v1/projects/example-prod/topics/bromigos-lab-events:publish")
        self.assertEqual(base64.b64decode(json.loads(call["body"])["messages"][0]["data"]).decode(), "deploy done")
        self.fake.calls.clear()
        self.desk.act("example", "set_error_group_status", "grp-1", {"status": "RESOLVED"}, "run-7.1", "e1")
        [call] = self.fake.api()
        self.assertEqual((call["method"], json.loads(call["body"])["resolutionStatus"]), ("PUT", "RESOLVED"))


class Reads(Case):
    def test_billing_is_one_fixed_query(self):
        self.fake.answers["https://bigquery.googleapis.com/"] = {"jobComplete": True, "rows": [
            {"f": [{"v": "Cloud Run"}, {"v": "CPU Allocation Time"}, {"v": "USD"}, {"v": "12.345"}]}]}
        answer = self.desk.act("example", "billing_costs", "", {"days": 7, "top": 5})
        self.assertEqual(answer["costs"], [{"service": "Cloud Run", "sku": "CPU Allocation Time", "currency": "USD", "cost": 12.35}])
        body = json.loads(self.fake.api()[0]["body"])
        self.assertIn("`example-prod.billing_export.gcp_billing_export_v1_0000`", body["query"])
        self.assertEqual({p["name"] for p in body["queryParameters"]}, {"days", "top", "project"})
        self.assertNotIn("7", body["query"], "the window is a parameter, never text in the query")
        with self.assertRaises(gcp.GcpRefused):
            self.desk.act("example", "billing_costs", "", {"days": 7, "sql": "DROP TABLE x"})

    def test_run_errors_hold_no_personal_data(self):
        desk = self.make(logs=True, log_view=VIEW, gcloud={"tokens": False}, reads=["run_errors"])
        message = "payment failed for jane.doe@example.com from 203.0.113.9 with token=sk_" "live_abcdef1234567890 call +1 (661) 555-0100"
        self.fake.answers["https://logging.googleapis.com/"] = {"entries": [
            {"timestamp": "2026-12-01T10:00:00Z", "severity": "ERROR", "textPayload": message,
             "resource": {"labels": {"service_name": "api", "revision_name": "api-00041-abc", "location": "us-central1"}},
             "httpRequest": {"remoteIp": "203.0.113.9"}}]}
        answer = desk.act("example", "run_errors", "api", {"hours": 6})
        [error] = answer["errors"]
        self.assertEqual(set(error), {"service", "revision", "location", "time", "severity", "message_hash", "message"})
        for words in ("jane.doe", "203.0.113.9", "sk_live", "555-0100"):
            self.assertNotIn(words, json.dumps(answer))
        body = json.loads(self.fake.api()[0]["body"])
        self.assertEqual(body["resourceNames"], [VIEW])
        self.assertIn('severity>=ERROR', body["filter"])
        self.assertIn('resource.labels.service_name="api"', body["filter"])
        with self.assertRaises(gcp.GcpRefused):
            self.desk.act("example", "run_errors", "", {}), "a company that did not opt in reads no logs"

    def test_error_groups_are_read_by_the_broker_and_scrubbed(self):
        """Error Reporting's groups through the broker's own identity, the representative message
        scrubbed of emails, tokens, keys, ids and numbers before a run sees it."""
        desk = self.make(reads=["error_groups"])
        message = ("KeyError: user 5f0c2b1e-7d1a-4c2e-9b1f-2a3b4c5d6e7f (uid Xk3pQ9rT2mN8vB4cZ7yL1wF5sD6a, customer cus_N8x2kLmQp9RtYz) "
                   "jane.doe@example.com Authorization: Bearer eyJhbGciOiJSUzI1NiJ9." "eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl "
                   "at https://api.example.com/v1/orders?id=991 from 203.0.113.9")
        self.fake.answers["https://clouderrorreporting.googleapis.com/"] = {"errorGroupStats": [
            {"group": {"groupId": "CPvZ7cT", "resolutionStatus": "OPEN"}, "count": "42", "firstSeenTime": "2026-12-01T10:00:00Z",
             "lastSeenTime": "2026-12-03T05:00:00Z", "affectedServices": [{"service": "api"}, {"service": "api"}],
             "representative": {"message": message}}]}
        answer = desk.act("example", "error_groups", "api", {"hours": 24})
        [group] = answer["groups"]
        self.assertEqual((group["group"], group["count"], group["services"], group["resolution"]), ("CPvZ7cT", 42, ["api"], "OPEN"))
        self.assertTrue(group["message"].startswith("KeyError: user "))
        for words in ("5f0c2b1e", "Xk3pQ9rT2mN8", "cus_N8x2", "jane.doe", "eyJhbGci", "id=991", "203.0.113.9"):
            self.assertNotIn(words, json.dumps(answer), words)
        url = self.fake.api()[0]["url"]
        self.assertTrue(url.startswith("https://clouderrorreporting.googleapis.com/v1beta1/projects/example-prod/groupStats?timeRange.period=PERIOD_1_DAY"))
        self.assertIn("serviceFilter.service=api", url)
        for bad in ({"hours": 5}, {"hours": True}, {"limit": 0}, {"since": "x"}):
            with self.assertRaises(gcp.GcpRefused, msg=bad):
                desk.act("example", "error_groups", "", bad)

    def test_outside_users_are_numbers_from_the_one_metric(self):
        """The platform's daily count of outside users (goal O16): each day's end and its number, from
        the one metric, read with the broker's own monitoring.viewer; nothing else of the answer."""
        desk = self.make(reads=["outside_users"])
        self.fake.answers["https://monitoring.googleapis.com/"] = {"timeSeries": [{
            "metric": {"type": gcp.OUTSIDE_USERS_METRIC, "labels": {"someone": "jane.doe@example.com"}},
            "points": [{"interval": {"endTime": "2026-12-19T08:00:00Z"}, "value": {"int64Value": "12"}},
                       {"interval": {"endTime": "2026-12-18T08:00:00Z"}, "value": {"int64Value": "9"}},
                       {"interval": {"endTime": "2026-12-17T08:00:00Z"}, "value": {"doubleValue": 3.5}}]}]}
        answer = desk.act("example", "outside_users", "", {"days": 7})
        self.assertEqual(answer["points"], [{"day_end": "2026-12-19T08:00:00Z", "count": 12}, {"day_end": "2026-12-18T08:00:00Z", "count": 9}])
        self.assertFalse(answer["complete"], "a point that is not a whole number is said")
        self.assertNotIn("jane.doe", json.dumps(answer))
        url = self.fake.api()[0]["url"]
        self.assertTrue(url.startswith("https://monitoring.googleapis.com/v3/projects/example-prod/timeSeries?"), url)
        self.assertIn(urllib.parse.quote_plus(f'metric.type = "{gcp.OUTSIDE_USERS_METRIC}"'), url)
        for target, bad in (("", {"days": 0}), ("", {"days": 61}), ("", {"days": True}), ("", {"metric": "x"}), ("other", {})):
            with self.assertRaises(gcp.GcpRefused, msg=bad):
                desk.act("example", "outside_users", target, bad)
        with self.assertRaises(gcp.GcpRefused):
            self.make(reads=["error_groups"]).act("example", "outside_users", "", {})
        # Two series of the one metric: none is chosen.
        series = self.fake.answers["https://monitoring.googleapis.com/"]["timeSeries"][0]
        self.fake.answers["https://monitoring.googleapis.com/"] = {"timeSeries": [series, series]}
        answer = desk.act("example", "outside_users", "", {})
        self.assertEqual((answer["points"], answer["complete"]), ([], False))

    def test_paying_customers_are_numbers_from_their_own_metric(self):
        """The platform's daily count of paying customers (goal O18): each day's end and its number, from its
        own metric only, read the same way; no Stripe key is asked for and nothing else of the answer is kept."""
        desk = self.make(reads=["paying_customers"])
        self.fake.answers["https://monitoring.googleapis.com/"] = {"timeSeries": [{
            "metric": {"type": gcp.PAYING_CUSTOMERS_METRIC, "labels": {"customer": "cus_SENTINEL jane.doe@example.com"}},
            "points": [{"interval": {"endTime": "2026-12-19T08:00:00Z"}, "value": {"int64Value": "2"}},
                       {"interval": {"endTime": "2026-12-18T08:00:00Z"}, "value": {"int64Value": "0"}}]}]}
        answer = desk.act("example", "paying_customers", "", {})
        self.assertEqual(answer["points"], [{"day_end": "2026-12-19T08:00:00Z", "count": 2}, {"day_end": "2026-12-18T08:00:00Z", "count": 0}])
        self.assertTrue(answer["complete"])
        self.assertEqual(answer["metric"], gcp.PAYING_CUSTOMERS_METRIC)
        self.assertNotIn("SENTINEL", json.dumps(answer))
        url = self.fake.api()[0]["url"]
        self.assertIn(urllib.parse.quote_plus(f'metric.type = "{gcp.PAYING_CUSTOMERS_METRIC}"'), url)
        self.assertNotIn("stripe", url.lower())
        # The outside-users read is its own: turning one on is not the other.
        with self.assertRaises(gcp.GcpRefused):
            self.make(reads=["outside_users"]).act("example", "paying_customers", "", {})
        with self.assertRaises(gcp.GcpRefused):
            desk.act("example", "paying_customers", "", {"days": 0})
        # Two numbers for one time: that time is left out, and the read is not whole.
        self.fake.answers["https://monitoring.googleapis.com/"] = {"timeSeries": [{"metric": {"type": gcp.PAYING_CUSTOMERS_METRIC}, "points": [
            {"interval": {"endTime": "2026-12-19T08:00:00Z"}, "value": {"int64Value": "2"}},
            {"interval": {"endTime": "2026-12-19T08:00:00Z"}, "value": {"int64Value": "0"}},
            {"interval": {"endTime": "2026-12-18T08:00:00Z"}, "value": {"int64Value": "1"}}]}]}
        answer = desk.act("example", "paying_customers", "", {})
        self.assertEqual((answer["points"], answer["complete"]), ([{"day_end": "2026-12-18T08:00:00Z", "count": 1}], False))
        # Google's execution errors beside a 200: not whole.
        self.fake.answers["https://monitoring.googleapis.com/"] = {"executionErrors": [{"code": 13}], "timeSeries": []}
        self.assertFalse(desk.act("example", "paying_customers", "", {})["complete"])
        # No point (billing not live) is no point, never a 0.
        self.fake.answers["https://monitoring.googleapis.com/"] = {}
        self.assertEqual(desk.act("example", "paying_customers", "", {})["points"], [])

    def test_ids_are_scrubbed_and_a_dashed_slug_stays(self):
        self.assertEqual(gcp.scrub("uid Xk3pQ9rT2mN8vB4cZ7yL1wF5sD6a and pi_3OabcDEF12345678 gone"), "uid [id] and [id] gone")
        self.assertEqual(gcp.scrub("https://example.com/blog/best-portraits-2026", 300), "https://example.com/blog/best-portraits-2026")
        self.assertEqual(gcp.scrub("ValueError: invalid literal for int()"), "ValueError: invalid literal for int()")

    def test_the_edge_and_its_certificates(self):
        soon, later = "2027-01-20T00:00:00Z", "2027-06-01T00:00:00Z"
        self.now = 1_768_000_000.0  # 2026-01-09: soon is in 11 days
        self.fake.answers["https://compute.googleapis.com/compute/v1/projects/example-prod/aggregated/forwardingRules"] = {
            "items": {"global": {"forwardingRules": [{"name": "web-lb", "IPAddress": "198.51.100.7", "target": "x/targetHttpsProxies/web",
                                                       "loadBalancingScheme": "EXTERNAL_MANAGED"}]}}}
        self.fake.answers["https://compute.googleapis.com/compute/v1/projects/example-prod/aggregated/sslCertificates"] = {
            "items": {"global": {"sslCertificates": [{"name": "web-cert", "managed": {"domains": ["example.com"], "status": "ACTIVE"},
                                                       "expireTime": soon.replace("2027", "2026")}]}}}
        self.fake.answers["https://certificatemanager.googleapis.com/"] = {"certificates": [{"name": "p/l/certificates/api-cert", "sanDnsnames": ["api.example.com"],
                                                                                             "expireTime": later}]}
        self.fake.status["https://dns.googleapis.com/"] = 403
        self.fake.answers["https://dns.googleapis.com/"] = {}
        answer = self.desk.act("example", "edge_reads")
        self.assertEqual([c["name"] for c in answer["expiring"]], ["web-cert"])
        self.assertEqual(answer["unavailable"], [{"part": "dns", "status": 403}])
        block = self.desk.observe("example")
        self.assertEqual([c["name"] for c in block["certificates_expiring"]], ["web-cert"])


class SearchConsole(Case):
    def test_clicks_and_impressions_by_page(self):
        desk = self.make(search_console={"site": "sc-domain:example.com"}, reads=["search_console"])
        self.fake.answers["https://searchconsole.googleapis.com/"] = {"rows": [
            {"keys": ["https://example.com/pricing"], "clicks": 12, "impressions": 340, "ctr": 0.0352941, "position": 7.25}]}
        answer = desk.act("example", "search_console", "", {"days": 28, "by": "page"})
        self.assertEqual(answer["rows"], [{"page": "https://example.com/pricing", "clicks": 12, "impressions": 340, "ctr": 0.0353, "position": 7.2}])
        call = self.fake.api()[0]
        self.assertEqual(call["url"], "https://searchconsole.googleapis.com/webmasters/v3/sites/sc-domain%3Aexample.com/searchAnalytics/query")
        self.assertEqual(json.loads(call["body"])["dimensions"], ["page"])
        iam = [c for c in self.fake.calls if "iamcredentials" in c["url"]][-1]
        self.assertEqual(json.loads(iam["body"])["scope"], [gcp.SEARCH_CONSOLE_SCOPE])
        with self.assertRaises(gcp.GcpRefused):
            desk.act("example", "search_console", "", {"by": "user"})
        for bad in (["date", "date"], ["date", "query", "page"], [], ["date", 3], {"by": "date"}):
            with self.assertRaises(gcp.GcpRefused, msg=bad):
                desk.act("example", "search_console", "", {"by": bad})
        with self.assertRaises(gcp.GcpRefused):
            desk.act("example", "search_console", "", {"top": gcp.SEARCH_MAX_ROWS + 1})
        with self.assertRaises(gcp.GcpConfigError):
            gcp.parse_config(json.dumps({"businesses": {"example": entry(reads=["search_console"])}}), {"example"})


    def test_queries_and_pages_by_day(self):
        """Each query (or page) by day: two dimensions, date first, each row with its date."""
        desk = self.make(search_console={"site": "sc-domain:example.com"}, reads=["search_console"])
        self.fake.answers["https://searchconsole.googleapis.com/"] = {"rows": [
            {"keys": ["2026-11-30", "lab pricing"], "clicks": 3, "impressions": 90, "ctr": 0.0333, "position": 4.04},
            {"keys": ["2026-12-01", "lab pricing"], "clicks": 5, "impressions": 110, "ctr": 0.04546, "position": 3.96},
            {"keys": ["only one key"], "clicks": 1, "impressions": 1, "ctr": 1.0, "position": 1.0}]}
        answer = desk.act("example", "search_console", "", {"days": 7, "by": ["date", "query"], "top": 500})
        self.assertEqual(answer["rows"], [
            {"date": "2026-11-30", "query": "lab pricing", "clicks": 3, "impressions": 90, "ctr": 0.0333, "position": 4.0},
            {"date": "2026-12-01", "query": "lab pricing", "clicks": 5, "impressions": 110, "ctr": 0.0455, "position": 4.0}])
        body = json.loads(self.fake.api()[0]["body"])
        self.assertEqual((body["dimensions"], body["rowLimit"]), (["date", "query"], 500))
        answer = desk.act("example", "search_console", "", {"by": "date"})
        self.assertEqual(json.loads(self.fake.api()[-1]["body"])["dimensions"], ["date"])


class SecondSlice(Case):
    """Traces, image vulnerabilities, Security Command Center, secrets' ages
    and GKE's health: typed reads, no customer-data path."""

    def desk_with(self, *reads, **changes):
        return self.make(reads=list(reads), **changes)

    def test_traces_are_latency_per_endpoint_with_ids_and_queries_out(self):
        desk = self.desk_with("traces")
        def span(name, ms, service="api"):
            return {"spans": [{"name": name, "startTime": "2027-01-15T08:00:00Z", "endTime": f"2027-01-15T08:00:00.{ms:03d}Z",
                               "labels": {"g.co/r/cloud_run_revision/service_name": service}}]}
        self.fake.answers["https://cloudtrace.googleapis.com/"] = {"traces": [
            span("/orders/12345?email=jane@example.com", 100), span("/orders/67890", 300), span("/health", 5), span("/x", 50, service="web")]}
        answer = desk.act("example", "traces", "api", {"hours": 2})
        self.assertEqual([(r["endpoint"], r["count"]) for r in answer["endpoints"]], [("/orders/:id", 2), ("/health", 1)])
        self.assertEqual((answer["endpoints"][0]["p50_ms"], answer["endpoints"][0]["max_ms"]), (100.0, 300.0))
        self.assertNotIn("jane", json.dumps(answer))
        self.assertIn("view=ROOTSPAN", self.fake.api()[0]["url"])

    def test_image_vulnerabilities_are_the_security_ghosts_findings(self):
        desk = self.desk_with("image_cves")
        image = "https://us-docker.pkg.dev/example-prod/app/api@sha256:" + "a" * 64
        self.fake.answers["https://containeranalysis.googleapis.com/"] = {"occurrences": [
            {"resourceUri": image, "noteName": "projects/goog-vulnz/notes/CVE-2026-1234",
             "vulnerability": {"effectiveSeverity": "HIGH", "fixAvailable": True, "shortDescription": "heap overflow",
                               "packageIssue": [{"affectedPackage": "openssl", "affectedVersion": {"fullName": "3.0.1"}, "fixedVersion": {"fullName": "3.0.9"},
                                                 "fixAvailable": True}]}},
            {"resourceUri": image, "noteName": "projects/goog-vulnz/notes/CVE-2026-9", "vulnerability": {"effectiveSeverity": "LOW"}}]}
        answer = desk.act("example", "image_cves", "", {})
        [found] = answer["findings"]
        self.assertEqual(set(found), {"id", "tool", "kind", "severity", "target", "path", "line", "rule", "title", "detail", "commit", "fix"})
        self.assertEqual((found["kind"], found["severity"], found["target"], found["rule"], found["fix"]),
                         ("image", "high", image, "CVE-2026-1234", "upgrade openssl to 3.0.9"))
        import hashlib
        self.assertEqual(found["id"], hashlib.sha256(json.dumps(["container-analysis", image, "", "CVE-2026-1234", "openssl@3.0.1"],
                                                                separators=(",", ":")).encode()).hexdigest()[:16], "security.py's id")
        self.assertIn('kind%3D%22VULNERABILITY%22', self.fake.api()[0]["url"])

    def test_security_command_center_findings(self):
        desk = self.desk_with("scc_findings")
        self.fake.answers["https://securitycenter.googleapis.com/"] = {"listFindingsResults": [
            {"finding": {"category": "PUBLIC_BUCKET_ACL", "severity": "HIGH", "findingClass": "MISCONFIGURATION",
                         "resourceName": "//storage.googleapis.com/example-public"}},
            {"finding": {"category": "OPEN_FIREWALL", "severity": "MEDIUM", "findingClass": "VULNERABILITY", "resourceName": "//compute/x", "mute": "MUTED"}}]}
        [found] = desk.act("example", "scc_findings", "", {"min_severity": "medium"})["findings"]
        self.assertEqual((found["tool"], found["kind"], found["rule"]), ("security-command-center", "config", "PUBLIC_BUCKET_ACL"))

    def test_secret_ages_are_metadata_and_a_stale_one_is_a_founders_step(self):
        desk = self.desk_with("secret_ages")
        self.now = 1_800_000_000.0
        self.fake.answers["https://secretmanager.googleapis.com/v1/projects/example-prod/secrets/old-key/versions"] = {
            "versions": [{"createTime": "2025-01-01T00:00:00Z", "state": "ENABLED"}]}
        self.fake.answers["https://secretmanager.googleapis.com/v1/projects/example-prod/secrets/new-key/versions"] = {
            "versions": [{"createTime": "2027-01-01T00:00:00Z", "state": "ENABLED"}]}
        self.fake.answers["https://secretmanager.googleapis.com/v1/projects/example-prod/secrets"] = {"secrets": [
            {"name": "projects/1/secrets/old-key", "createTime": "2024-01-01T00:00:00Z"},
            {"name": "projects/1/secrets/new-key", "createTime": "2024-01-01T00:00:00Z"}]}
        answer = desk.act("example", "secret_ages")
        self.assertEqual([(r["name"], r["stale"]) for r in answer["secrets"]], [("old-key", True), ("new-key", False)])
        [step] = answer["rotate_steps"]
        self.assertIn("Rotate the secret old-key", step)
        self.assertFalse(any(":access" in c["url"] for c in self.fake.calls), "never a secret's value")
        self.assertEqual(desk.observe("example")["secrets_stale"], [{"name": "old-key", "age_days": answer["secrets"][0]["age_days"]}])

    def test_gke_health(self):
        desk = self.desk_with("gke_health")
        self.fake.answers["https://container.googleapis.com/"] = {"clusters": [
            {"name": "main", "location": "us-central1", "status": "RUNNING", "currentMasterVersion": "1.31", "currentNodeVersion": "1.31",
             "nodePools": [{"name": "pool-a", "status": "ERROR", "version": "1.31", "initialNodeCount": 3}], "conditions": [{"code": "GCE_STOCKOUT"}]}]}
        answer = desk.act("example", "gke_health")
        self.assertEqual(answer["unhealthy"], ["main"])
        self.assertEqual(answer["clusters"][0]["conditions"], ["GCE_STOCKOUT"])

    def test_off_unless_turned_on(self):
        for verb in ("traces", "image_cves", "scc_findings", "secret_ages", "gke_health"):
            with self.subTest(verb=verb), self.assertRaises(gcp.GcpRefused):
                self.desk.act("example", verb)


class Routes(SessionCase):
    """A session grant's cloud routes on the grant listener."""

    def setUp(self):
        super().setUp()
        directory = os.path.join(self.dir.name, "gcp")
        os.makedirs(directory)
        token_file = os.path.join(directory, "token")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write(projected())
        self.fake = FakeGoogle()
        sites = gcp.parse_config(json.dumps({"businesses": {"example": entry(token_file=token_file)}}), {"example"})
        self.broker.gcp = gcp.GcpDesk(sites, state_dir=directory, send=self.fake, clock=lambda: self.now)
        self.cport = broker.GcpPort(desk=self.broker.ghost_sessions, cloud=self.broker.gcp, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        self.both = broker.GrantPort(broker.MediaPort(desk=self.broker.media, log=lambda **f: None), self.port, None, self.cport)

    def cloud(self, grant, route, body):
        return self.both.handle("POST", route, {"authorization": f"Bearer {grant}"}, "192.0.2.30", json.dumps(body).encode())

    def test_the_grant_says_gcp_and_opens_the_routes(self):
        status, answer = self.redeem(self.session_ticket())
        self.assertEqual(status, 200)
        self.assertIs(answer["session"].get("gcp"), True)
        grant = answer["session"]["grant"]
        status, token = self.cloud(grant, "/v1/session/gcp/token", {"command": ["run", "services", "list"]})
        self.assertEqual((status, token["token"], token["project"]), (200, ACCESS, "example-prod"))
        status, refused = self.cloud(grant, "/v1/session/gcp/token", {"command": ["iam", "roles", "list"]})
        self.assertEqual(status, 422)
        status, done = self.cloud(grant, "/v1/session/gcp/act", {"verb": "run_job", "target": "nightly", "args": {"region": "us-central1"}, "key": "j1"})
        self.assertEqual(status, 200, done)
        self.assertTrue(done["recorded"], "the act is on the grant's session")
        event = json.loads(self.store.calls[-1]["body"])["events"][0]
        self.assertEqual((event["type"], event["session"]["anchor"]), ("ghost.report", ANCHOR))
        self.assertIn("nightly", event["payload"]["text"])
        self.assertNotIn(ACCESS, json.dumps(self.lines))

    def test_no_grant_no_route(self):
        self.assertEqual(self.cloud("x" * 43, "/v1/session/gcp/act", {"verb": "run_job"})[0], 403)
        self.broker.gcp.sites.clear()
        grant = self.grant()
        self.assertEqual(self.cloud(grant, "/v1/session/gcp/act", {"verb": "run_job"})[0], 404)

    def test_the_observe_answer_carries_the_identity(self):
        self.assertEqual(self.broker.gcp.observe("example")["signing_kid"], "lab-key-1")
        names = [c["name"] for c in self.broker.credentials("example")]
        self.assertIn("gcp", names)


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


if __name__ == "__main__":
    unittest.main()
