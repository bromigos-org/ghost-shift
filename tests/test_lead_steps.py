"""scripts/lead_tick.py: the tick's two steps for the lead. `fetch` asks the
account broker for the lead's pending requests before the plan; `report`
tells it what became of them after Act.

The broker is a stand-in HTTP server on 127.0.0.1 and GitHub's identity
token endpoint a stand-in function, as in test_feed_mirror.py. The broker's
own side (who may ask, and what it checks) is tested in broker/tests."""

import contextlib
import dataclasses
import importlib.util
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

    open_web = False

    def run_step(self, *arguments, source="broker", **changes):
        cfg = dataclasses.replace(config.parse(fx.BUSINESS + f"\naccounts:\n  source: {source}\n"), open_web=self.open_web)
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
        seen, desk, events, meet, rule = self.broker.seen
        self.assertEqual((seen["method"], seen["path"], seen["authorization"]), ("GET", "/v1/lead/pending", f"Bearer {IDENTITY}"))
        self.assertEqual((desk["method"], desk["path"]), ("POST", "/v1/desk/tickets"), "and VECTOR's desk's tickets (docs/desk.md)")
        self.assertEqual((events["method"], events["path"]), ("POST", "/v1/events/tickets"), "and the alerts' tickets (docs/events.md)")
        self.assertEqual((meet["method"], meet["path"]), ("POST", "/v1/meet/calls"), "and the calls Meet wrote up (docs/meetings.md)")
        self.assertEqual((rule["path"], json.loads(rule["body"])), ("/v1/lead/ticket-rule", {"schema": 1, "tracker": ""}),
                         "and with no tracker, no ticket is filed at once")
        with open(self.lead, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"requests": [{"request_id": "a" * 32}]})
        self.assertEqual(oct(os.stat(self.lead).st_mode & 0o777), "0o600")

    def test_a_founder_question_the_broker_had_no_room_for_is_named(self):
        # NORTHWIND, 2026-12-09: Q-43 (ticket 7) was queued and not posted, and no line said so.
        key = "linear/ddcd9b08-75c3-4204-8de8-c94945f87192"
        self.broker.queue(200, {"schema": 1, "requests": [], "posts_left": [key, "../etc"]})
        printed = self.run_step("fetch", self.lead)
        self.assertIn(f"Founder question not posted on {key}: the broker's answer had no room for it this tick; it is served next tick.", printed)
        self.assertNotIn("../etc", printed)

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

    def test_every_outcome_is_told_in_batches_the_broker_takes(self):
        # The founder questions' posts are not counted toward a tick's requests: a tick may decide more than one batch.
        results = [dict(RESULT, request_id=f"{n:032x}", rule="question.asked", outcome="never") for n in range(1, 2 * lead_tick.MAX_RESULTS + 6)]
        self.write(self.plan, {"lead_results": results})
        for _ in range(3):
            self.broker.queue(200, {"status": "recorded"})
        self.assertIn(f"{len(results)} request(s) of the lead", self.run_step("report", self.plan, self.results))
        sent = [json.loads(seen["body"])["results"] for seen in self.broker.seen]
        self.assertEqual([len(batch) for batch in sent], [lead_tick.MAX_RESULTS, lead_tick.MAX_RESULTS, 5])
        self.assertEqual([r["request_id"] for batch in sent for r in batch], [r["request_id"] for r in results])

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

    # -- where the repositories live (broker/homes.py; docs/security.md) ----

    def homes(self, text, *statuses):
        """The step with this projects.yml (None: there is none): (what it printed, the bodies the broker got)."""
        path = os.path.join(self.dir.name, "projects.yml")
        if text is not None:
            self.write_text(path, text)
        elif os.path.exists(path):
            os.unlink(path)
        self.broker.seen.clear()
        for status in statuses:
            self.broker.queue(status, {"schema": 1, "kept": 0, "forge": []})
        real = lead_tick.projects.load_homes
        with mock.patch.object(lead_tick.projects, "load_homes", lambda _path=None: real(path)):
            printed = self.run_step("homes")
        for seen in self.broker.seen:
            self.assertEqual((seen["method"], seen["path"], seen["authorization"]), ("POST", "/v1/homes", f"Bearer {IDENTITY}"))
        return printed, [json.loads(seen["body"]) for seen in self.broker.seen]

    def write_text(self, path, text):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_the_broker_is_told_where_each_repository_lives(self):
        entry = "  {name}:\n    status: paused\n    about: A repository of this test.\n    visibility: private\n"
        listed = "projects:\n" + entry.format(name="app") + entry.format(name="site")
        printed, told = self.homes(listed, 200)
        self.assertEqual(told, [{"schema": 1, "homes": {"app": "github", "site": "github"}}], printed)
        self.assertIn("all on GitHub", printed)
        moved = "projects:\n" + entry.format(name="app") + "    home: forge\n" + entry.format(name="site")
        printed, told = self.homes(moved, 200)
        self.assertEqual(told, [{"schema": 1, "homes": {"app": "forge", "site": "github"}}])
        self.assertIn("on the lab's forge: app.", printed)
        # Which are public goes along once every run has the open web, and not for a trial: an older broker refuses the key.
        shown = listed + entry.format(name="shown").replace("private", "public")
        for self.open_web, public in ((True, {"public": ["shown"]}), ("trial", {}), (False, {})):
            self.assertEqual(self.homes(shown, 200)[1], [{"schema": 1, "homes": {"app": "github", "shown": "github", "site": "github"}, **public}])
        self.open_web = True
        self.assertEqual(self.homes("projects: [", 200)[1], [{"schema": 1, "homes": None}])
        self.open_web = False
        # A business with no projects.yml has moved nothing.
        self.assertEqual(self.homes(None, 200)[1], [{"schema": 1, "homes": {}}])
        # One that does not load is said, never left out: the broker's last list may be wrong.
        printed, told = self.homes("projects: [", 200)
        self.assertEqual(told, [{"schema": 1, "homes": None}])
        self.assertIn("::warning::where the repositories live: projects.yml does not load", printed)
        # A broker from before it: nothing to say while none has moved, and a warning once one has.
        self.assertNotIn("::warning::", self.homes(listed, 404)[0])
        self.assertIn("::warning::", self.homes(moved, 404)[0])
        self.assertIn("::warning::", self.homes(listed, 409)[0])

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

    def test_fetch_keeps_the_accounts_own_readings_for_the_plan(self):
        """Each account's usage as Anthropic said it (broker/planusage.py): kept
        for the plan, each to its shape; the accounts not read are named."""
        good = {"account": 2, "window": "seven_day", "utilization": 0.93, "resets_at": "2027-01-20T17:00:00Z", "read_at": "2027-01-15T07:58:00Z"}
        bad = [dict(good, window="seven_day_opus"), dict(good, utilization=93), dict(good, account=0), dict(good, read_at="now"),
               dict(good, extra=1), "x"]
        self.broker.queue(200, {"schema": 1, "requests": [], "usage": [good, *bad],
                                "usage_unread": [{"account": 3, "why": "scope", "status": 403}, {"account": 4, "why": "odd", "status": 0}]})
        printed = self.run_step("fetch", self.lead)
        self.assertIn("Account 2 is at 93% of its week (Anthropic's reading; resets 2027-01-20T17:00:00Z).", printed)
        self.assertIn("Account 3's own usage was not read: its token may not read usage (a sign-in token made for inference alone) (403); "
                      "the plan uses the ledger's readings.", printed)
        self.assertNotIn("Account 4", printed)
        with open(self.lead, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"requests": [], "usage": [good]})
        cfg = config.parse(fx.BUSINESS + "\naccounts:\n  source: broker\n")
        self.assertEqual(plan_script.plan_usage(cfg, self.lead), [{"account": 2, "window": "seven_day", "utilization": 0.93,
                                                                    "resets_at": markers.parse_time("2027-01-20T17:00:00Z"),
                                                                    "read_at": markers.parse_time("2027-01-15T07:58:00Z")}])
        # A broker from before it (or with its reader off): no key, and the plan uses the ledger alone.
        self.broker.queue(200, {"schema": 1, "requests": []})
        self.assertNotIn("Anthropic", self.run_step("fetch", self.lead))
        self.assertIsNone(plan_script.plan_usage(cfg, self.lead))
        self.assertIsNone(plan_script.plan_usage(config.parse(fx.BUSINESS + "\naccounts:\n  source: github-secrets\n"), self.lead))

    def test_fetch_keeps_the_other_businesses_runs_on_shared_accounts_for_the_plan(self):
        """broker holds.py `Spends`: the other businesses' runs on this one's
        Claude subscriptions, kept to their shape for the plan's `unreported`."""
        good = {"account": 4, "at": "2027-01-15T07:58:00Z"}
        bad = [dict(good, account=0), dict(good, at="now"), dict(good, extra=1), "x"]
        self.broker.queue(200, {"schema": 1, "requests": [], "shared": [good, *bad]})
        self.run_step("fetch", self.lead)
        with open(self.lead, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"requests": [], "shared": [good]})
        cfg = config.parse(fx.BUSINESS + "\naccounts:\n  source: broker\n")
        self.assertEqual(plan_script.shared_starts(cfg, self.lead), [(4, markers.parse_time("2027-01-15T07:58:00Z"))])
        self.broker.queue(200, {"schema": 1, "requests": []})
        self.run_step("fetch", self.lead)
        self.assertIsNone(plan_script.shared_starts(cfg, self.lead))

    def test_the_other_companies_waiting_tickets_reach_the_plan_and_ours_reach_the_broker(self):
        """Research 1.4, "Company shares"."""
        self.broker.queue(200, {"schema": 1, "requests": [], "others_ready": [{"count": 4, "at": "2027-01-15T07:58:00Z"}, {"count": 2, "at": "2027-01-15T07:59:00Z"},
                                                                              {"count": -1, "at": "2027-01-15T07:59:00Z"}, "x"]})
        self.run_step("fetch", self.lead)
        cfg = config.parse(fx.BUSINESS + "\naccounts:\n  source: broker\n")
        self.assertEqual(plan_script.others_ready(cfg, self.lead), 6)
        self.broker.queue(200, {"schema": 1, "requests": []})
        self.run_step("fetch", self.lead)
        self.assertIsNone(plan_script.others_ready(cfg, self.lead), "a broker from before it")
        self.write(self.plan, {"ready_waiting": 3})
        self.broker.queue(200, {"status": "recorded"})
        self.run_step("report", self.plan, self.results)
        (seen,) = [s for s in self.broker.seen if s["path"] == "/v1/lead/ready"]
        self.assertEqual(json.loads(seen["body"]), {"schema": 1, "ready": 3})

    def test_fetch_leaves_the_rule_for_the_owners_tickets_with_the_broker(self):
        """docs/lead.md, "Filed at once": by it the broker files a ticket the
        owner asks for as he asks. A tick that yields has fetched too."""
        extra = "\ntickets:\n  plane:\n    workspace: acme\n    projects:\n      BROMI:\n        default_repo: \"\"\npeople:\n  louie-gh:\n    plane: Louie R\n"
        rules = 'lead:\n  owner: alice\n  review_by: "2027-02-27"\ntracker_items:\n  enabled: true\n  provenance: [owner_verified, request_answer_member]\n  per_day: 3\n'

        before = 4      # the requests, and the desk's, the alerts' and the calls' tickets

        def sent(answer=(200, {"status": "recorded"}), **load):
            self.broker.seen.clear()
            for _earlier in range(before):
                self.broker.queue(200, {"schema": 1, "requests": []})
            self.broker.queue(*answer)
            with mock.patch.object(fx, "BUSINESS", fx.BUSINESS + extra), mock.patch.object(lead_tick.policies, "load", **load):
                printed = self.run_step("fetch", self.lead)
            seen = self.broker.seen[before]
            self.assertEqual((seen["method"], seen["path"], len(self.broker.seen)), ("POST", "/v1/lead/ticket-rule", before + 1), "the last thing fetch does")
            return json.loads(seen["body"]), printed

        rule, printed = sent(return_value=lead_tick.policies.parse(rules))
        self.assertEqual(rule, {"schema": 1, "tracker": "plane", "project": "BROMI", "per_intake": 5, "per_day": 3, "provenance": ["owner_verified"],
                                "review_by": "2027-02-27", "people": {"louie-gh": "Louie R", "louie r": "Louie R"}})
        self.assertNotIn("rule for the owner", printed)
        # A policy with no last day and no limit (`none`): the step crashed on it from the day it landed (2026-12-24), and the
        # broker would have refused its counts. What is sent is what the broker's own reader takes.
        endless, _printed = sent(return_value=lead_tick.policies.parse(rules.replace('"2027-02-27"', "none").replace("per_day: 3", "per_day: none\n  per_intake: none")))
        self.assertEqual(endless, dict(rule, review_by="2099-12-31", per_intake=1000, per_day=1000))
        spec = importlib.util.spec_from_file_location("ticketsnow_as_it_is", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker", "ticketsnow.py"))
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        for said in (rule, endless):
            self.assertIsNotNone(broker.parse_rule(said))
        off = {"schema": 1, "tracker": ""}
        self.assertEqual(sent(return_value=lead_tick.policies.parse(rules.replace("enabled: true", "enabled: false")))[0], off)
        self.assertEqual(sent(side_effect=lead_tick.policies.PolicyError("no"))[0], off, "a policy that does not load files nothing at once")
        # A broker from before it says 404, and nothing is said; another answer is, and the step still stands.
        self.assertNotIn("rule for the owner", sent((404, {}), return_value=lead_tick.policies.parse(rules))[1])
        self.assertIn("rule for the owner's tickets was not left with the broker (it answered 503)", sent((503, {}), return_value=lead_tick.policies.parse(rules))[1])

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
