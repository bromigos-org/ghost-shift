"""scripts/lead_tick.py: the tick's two steps for the lead. `fetch` asks the
account broker for the lead's pending requests before the plan; `report`
tells it what became of them after Act.

The broker is a stand-in HTTP server on 127.0.0.1 and GitHub's identity
token endpoint a stand-in function, as in test_feed_mirror.py. The broker's
own side (who may ask, and what it checks) is tested in broker/tests."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import fake_github as fx

import lead_tick
import plan as plan_script
from agentlib import brokerclient, config, markers

IDENTITY = "aGVhZGVy.Y2xhaW1z.c2lnbmF0dXJl"
REQUEST_URL = "https://runner.example.invalid/idtoken?api-version=2.0"
RESULT = {"request_id": "a" * 32, "outcome": "start", "rule": "start_alone.fix", "repo": "app", "issue": 12}


class Broker:
    """Answers what the test queued; by default the way a broker answers
    that has the lead's routes."""

    def __init__(self, case):
        self.answers = []
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, body=b""):
                outer.seen.append({"method": self.command, "path": self.path, "authorization": self.headers.get("Authorization"), "body": body})
                status, payload = outer.answers.pop(0) if outer.answers else (200, b'{"schema":1,"requests":[]}')
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self.answer()

            def do_POST(self):
                self.answer(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def queue(self, status, body):
        self.answers.append((status, json.dumps(body).encode() if isinstance(body, (dict, list)) else body))


class Steps(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.lead = os.path.join(self.dir.name, "lead.json")
        self.plan = os.path.join(self.dir.name, "plan.json")
        self.results = os.path.join(self.dir.name, "lead-results.json")
        self.identity_asked = 0

    def run_step(self, *arguments, source="broker", **changes):
        cfg = config.parse(fx.BUSINESS + f"\naccounts:\n  source: {source}\n")
        variables = {"AGENT_BROKER_URL": self.broker.url, "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL,
                     "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "runner-request-token"}
        variables.update(changes)
        real = brokerclient.answer

        def answer(request, max_bytes=brokerclient.MAX_ANSWER_BYTES):
            if request.full_url.startswith("https://runner.example.invalid/"):
                self.identity_asked += 1
                return 200, {"value": IDENTITY}
            return real(request, max_bytes)

        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(brokerclient, "answer", answer), \
                mock.patch.object(lead_tick.config, "load", lambda *a, **k: cfg), contextlib.redirect_stdout(out):
            for name in list(variables):
                if not variables[name]:
                    os.environ.pop(name, None)
            code = lead_tick.main(list(arguments))
        self.assertEqual(code, 0, "never a failed tick")
        return out.getvalue()

    def warned(self, printed, words):
        warnings = [line for line in printed.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, printed)
        self.assertIn(words, warnings[0])
        self.assertNotIn("::error::", printed)

    def write(self, path, document):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(document, handle)

    # -- fetch -------------------------------------------------------------
    def test_fetch_leaves_the_pending_requests_for_the_plan(self):
        self.broker.queue(200, {"schema": 1, "requests": [{"request_id": "a" * 32}]})
        printed = self.run_step("fetch", self.lead)
        self.assertIn("1 request(s) of the lead are waiting", printed)
        seen, desk, events = self.broker.seen
        self.assertEqual((seen["method"], seen["path"], seen["authorization"]), ("GET", "/v1/lead/pending", f"Bearer {IDENTITY}"))
        self.assertEqual((desk["method"], desk["path"]), ("POST", "/v1/desk/tickets"), "and VECTOR's desk's tickets (docs/desk.md)")
        self.assertEqual((events["method"], events["path"]), ("POST", "/v1/events/tickets"), "and the alerts' tickets (docs/events.md)")
        with open(self.lead, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"requests": [{"request_id": "a" * 32}]})
        self.assertEqual(oct(os.stat(self.lead).st_mode & 0o777), "0o600")

    def test_against_a_broker_without_the_lead_the_tick_carries_on_with_one_warning(self):
        for status in (404, 405):
            self.broker.queue(status, {"error": "not found"})
            self.warned(self.run_step("fetch", self.lead), "older than this workflow")
            self.assertFalse(os.path.exists(self.lead), "no file: the plan decides nothing of the lead's")

    def test_every_other_failure_is_one_warning_and_no_file(self):
        for status, words in ((403, "refused this job's identity"), (503, "cannot verify"), (500, "answered 500")):
            self.broker.queue(status, {"error": "x"})
            self.warned(self.run_step("fetch", self.lead), words)
        for body in (b"not json", {"schema": 2, "requests": []}, {"schema": 1, "requests": {}}):
            self.broker.queue(200, body)
            self.warned(self.run_step("fetch", self.lead), "not a list of the lead's requests")
        self.assertFalse(os.path.exists(self.lead))
        self.warned(self.run_step("fetch", self.lead, AGENT_BROKER_URL="http://127.0.0.1:1"), "did not answer")
        self.warned(self.run_step("fetch", self.lead, AGENT_BROKER_URL="not a url"), "AGENT_BROKER_URL")
        self.warned(self.run_step("fetch", self.lead, GITHUB_REPOSITORY="acme/other"), "this is acme/other")
        self.warned(self.run_step("fetch", self.lead, ACTIONS_ID_TOKEN_REQUEST_URL=""), "id-token")

    def test_without_a_broker_nothing_is_asked(self):
        for printed in (self.run_step("fetch", self.lead, source="github-secrets"), self.run_step("fetch", self.lead, AGENT_BROKER_URL="")):
            self.assertIn("There is no account broker", printed)
        self.assertEqual((self.broker.seen, self.identity_asked), ([], 0))

    # -- report ------------------------------------------------------------
    def test_report_tells_the_broker_what_the_plan_and_act_decided(self):
        recorded = dict(RESULT, request_id="b" * 32, outcome="propose", rule="size", issue=13)
        self.write(self.plan, {"lead_results": [recorded, dict(RESULT, outcome="propose")]})
        self.write(self.results, {"results": [RESULT]})
        self.broker.queue(200, {"status": "recorded", "results": 2})
        printed = self.run_step("report", self.plan, self.results)
        self.assertIn("2 request(s) of the lead", printed)
        (seen,) = self.broker.seen
        self.assertEqual((seen["method"], seen["path"], seen["authorization"]), ("POST", "/v1/lead/results", f"Bearer {IDENTITY}"))
        self.assertEqual(json.loads(seen["body"]), {"results": [recorded, RESULT]}, "Act's word on a request wins over the plan's")

    def test_nothing_to_report_asks_for_nothing(self):
        self.write(self.plan, {"lead_results": []})
        self.assertIn("nothing to report", self.run_step("report", self.plan, self.results))
        self.assertEqual((self.broker.seen, self.identity_asked), ([], 0))

    def test_results_that_are_not_ones_are_left_out(self):
        bad = [dict(RESULT, request_id="x"), dict(RESULT, outcome="started"), dict(RESULT, issue=True), dict(RESULT, rule="A B"), dict(RESULT, repo="a/b"), "x"]
        self.write(self.plan, {"lead_results": bad})
        self.assertIn("nothing to report", self.run_step("report", self.plan, self.results))

    def test_a_broker_without_the_lead_keeps_the_requests_pending(self):
        self.write(self.results, {"results": [RESULT]})
        for status in (404, 413):
            self.broker.queue(status, {"error": "x"})
            self.warned(self.run_step("report", self.plan, self.results), "older than this workflow")

    def test_unreadable_files_are_one_warning(self):
        with open(self.plan, "w") as handle:
            handle.write("{not json")
        self.warned(self.run_step("report", self.plan, self.results), "plan.json is not JSON")

    # -- holds on Claude accounts (broker/holds.py; docs/accounts.md) ------
    REPORT = {"account": 1, "until": "2027-01-15T11:00:00Z", "at": "2027-01-15T07:59:00Z", "by": "work", "run": 4242}

    def test_fetch_keeps_the_brokers_holds_for_the_plan(self):
        holds = [{"account": 1, "until": "2027-01-20T08:02:00Z"}, {"account": "2", "until": "2027-01-20T08:02:00Z"},
                 {"account": 3, "until": "tomorrow"}, {"account": 4, "until": "2027-01-20T08:02:00Z", "extra": 1}]
        self.broker.queue(200, {"schema": 1, "requests": [], "accounts": [1, 2, 3], "holds": holds})
        printed = self.run_step("fetch", self.lead)
        self.assertIn("Account 1 is held at its limit until 2027-01-20T08:02:00Z.", printed)
        with open(self.lead, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"requests": [], "accounts": [1, 2, 3], "holds": [{"account": 1, "until": "2027-01-20T08:02:00Z"}]})
        cfg = config.parse(fx.BUSINESS + "\naccounts:\n  source: broker\n")
        self.assertEqual(plan_script.account_holds(cfg, self.lead), {1: markers.parse_time("2027-01-20T08:02:00Z")})
        # A broker from before holds: no key, and the plan changes nothing.
        self.broker.queue(200, {"schema": 1, "requests": []})
        self.run_step("fetch", self.lead)
        self.assertIsNone(plan_script.account_holds(cfg, self.lead))
        self.assertIsNone(plan_script.account_holds(config.parse(fx.BUSINESS + "\naccounts:\n  source: github-secrets\n"), self.lead))

    def test_report_leaves_the_plans_limit_reports_with_the_broker(self):
        bad = [dict(self.REPORT, account=0), dict(self.REPORT, by="lead"), dict(self.REPORT, run=True), dict(self.REPORT, until="soon"), "x"]
        self.write(self.plan, {"accounts": {"reports": [self.REPORT, *bad]}})
        self.broker.queue(200, {"schema": 1, "held": [{"account": 1, "until": "2027-01-15T11:02:00Z"}]})
        printed = self.run_step("report", self.plan, self.results)
        self.assertIn("1 account limit(s) left with the broker", printed)
        (seen,) = self.broker.seen
        self.assertEqual((seen["method"], seen["path"], seen["authorization"]), ("POST", "/v1/holds", f"Bearer {IDENTITY}"))
        self.assertEqual(json.loads(seen["body"]), {"schema": 1, "holds": [self.REPORT]})
        # None left: the empty list goes too, and lifts what the business held.
        self.write(self.plan, {"accounts": {"reports": []}})
        self.broker.queue(200, {"schema": 1, "held": []})
        self.run_step("report", self.plan, self.results)
        self.assertEqual(json.loads(self.broker.seen[-1]["body"]), {"schema": 1, "holds": []})

    def test_a_broker_without_holds_is_told_nothing_and_nothing_fails(self):
        self.write(self.plan, {"accounts": {"reports": [self.REPORT]}})
        for status in (404, 405):
            self.broker.queue(status, {"error": "not found"})
            printed = self.run_step("report", self.plan, self.results)
            self.assertIn("keeps no holds on accounts yet", printed)
            self.assertNotIn("::warning::", printed)
        # A plan from before the reports asks for nothing.
        self.broker.seen.clear()
        self.write(self.plan, {"accounts": {"count": 2}})
        self.run_step("report", self.plan, self.results)
        self.assertEqual(self.broker.seen, [])

    def test_usage(self):
        self.assertIn("usage", self.run_step("fetch"))
        self.assertIn("usage", self.run_step("report", self.plan))


if __name__ == "__main__":
    unittest.main()
