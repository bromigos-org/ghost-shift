"""VECTOR's desk started and stopped from the app (deskstarter.py; docs/desk.md,
"Start and stop from the app"): the broker takes an owner's request from the
store as the relay, dispatches the desk workflow with the business's events
App (its control repository alone), spends a start once at the desk run's
ticket, tells a running desk to stop, and says how each went. GitHub and the
store are fakes. No network."""

import base64
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deskstarter  # noqa: E402
import relay  # noqa: E402

NOW = 1796000000.0
REPO = "example-org/control"
RID = "dsr_" + "a" * 24
TOKEN = "ghs_starter" + "k" * 30


def record(**more):
    r = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "given_by": "acct_owner", "role": "owner",
         "given_at": "2026-12-03T18:00:00Z", "expires_at": "2026-12-03T18:10:00Z", "date": "2026-12-03"}
    r.update(more)
    return r


class FakeGitHub:
    def __init__(self):
        self.calls, self.dispatch = [], 204

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace("https://api.github.com", "")
        self.calls.append((method, path, headers.get("Authorization", "")[:12], json.loads(body) if body else None))
        if method == "GET" and path == f"/repos/{REPO}/installation":
            return 200, {}, json.dumps({"id": 4242}).encode()
        if method == "POST" and path == "/app/installations/4242/access_tokens":
            return 201, {}, json.dumps({"token": TOKEN, "expires_at": "2026-12-03T19:00:00Z"}).encode()
        if method == "POST" and path in (f"/repos/{REPO}/actions/workflows/{w}/dispatches" for w in ("desk.yml", "desk-prepare.yml")):
            return self.dispatch, {}, b"" if self.dispatch == 204 else b'{"message":"no"}'
        return 404, {}, b"{}"

    def dispatches(self):
        return [c for c in self.calls if c[1].endswith("/dispatches")]


class FakeRelay:
    url = "http://store.example.test:8091/v1/append"

    def __init__(self):
        self.pending, self.said = [], []

    def token(self):
        return "writer-token"

    def send(self, url, headers, data, timeout, method="POST"):
        assert headers["Session-Tenant"] == "example"
        if method == "GET" and url.endswith("/v1/desk/requests"):
            return 200, json.dumps({"schema": 1, "requests": self.pending}).encode()
        if method == "POST" and "/v1/desk/requests/" in url:
            self.said.append((url.rsplit("/", 2)[1], json.loads(data)))
            return 200, b'{"schema":1}'
        return 404, b"{}"


class Starter(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        app = os.path.join(self.dir.name, "example")
        os.makedirs(app)
        for name, value in (("github_app_id", b"123456"), ("github_app_private_key", b"a stand-in: the JWT is faked")):
            with open(os.path.join(app, name), "wb") as handle:
                handle.write(value)
        self.now = NOW
        self.github, self.relay, self.lines = FakeGitHub(), FakeRelay(), []
        self.starter = deskstarter.DeskStarter({"example": (REPO, "main")}, self.dir.name, self.relay, log=lambda **f: self.lines.append(f),
                                               send=self.github, clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig")

    def queue(self, action="start", rec=None, sig="ed25519:" + "A" * 86):
        self.relay.pending = [{"request_id": RID, "action": action, "record": rec or record(action=action), "sig": sig}]

    def test_an_owners_start_dispatches_the_desk_with_the_record_and_is_spent_once(self):
        self.queue()
        self.assertEqual(self.starter.once("example"), ["dispatched"])
        (call,) = self.github.dispatches()
        self.assertEqual((call[1], call[2], call[3]["ref"]), (f"/repos/{REPO}/actions/workflows/desk.yml/dispatches", "Bearer ghs_s", "main"))
        inputs = call[3]["inputs"]
        sent = json.loads(base64.urlsafe_b64decode(inputs["request"] + "=" * (-len(inputs["request"]) % 4)))
        self.assertEqual((sent, inputs["date"], inputs["request_sig"]), (record(), "2026-12-03", "ed25519:" + "A" * 86))
        self.assertEqual(self.relay.said[-1], (RID, {"schema": 1, "state": "carried",
                                                     "line": "Asked GitHub to start VECTOR's desk: its machine is up in a few minutes."}))
        # the token is the control repository's alone
        mint = next(c for c in self.github.calls if c[1].endswith("/access_tokens"))
        self.assertEqual(mint[3]["repositories"], ["control"])
        # the run's ticket spends it once, for this business only
        self.assertFalse(self.starter.consume("other", RID))
        self.assertTrue(self.starter.consume("example", RID))
        self.assertFalse(self.starter.consume("example", RID), "once")
        self.assertEqual(self.relay.said[-1][1]["state"], "done")
        self.assertNotIn(TOKEN, json.dumps(self.lines))
        self.assertNotIn("A" * 86, json.dumps(self.lines), "never the signature in a line")

    def test_a_sign_in_start_dispatches_the_desk_in_sign_in_mode(self):
        """`bromigos desk sign-in`: the record's mode becomes the run's input; a call's start names none."""
        rec = record(mode="sign_in")
        del rec["date"]
        self.queue(rec=rec)
        self.assertEqual(self.starter.once("example"), ["dispatched"])
        (call,) = self.github.dispatches()
        self.assertEqual((call[3]["inputs"]["mode"], call[3]["inputs"]["date"]), ("sign-in", ""))
        self.assertIn("for its seat's sign-in: this is the desk that starts for each call", self.relay.said[-1][1]["line"])
        self.assertLessEqual(len(self.relay.said[-1][1]["line"]), 200)
        self.queue()
        self.starter.once("example")
        self.assertNotIn("mode", self.github.dispatches()[-1][3]["inputs"])
        for bad in (record(mode="seat"), record(action="stop", mode="sign_in")):
            self.queue(action=bad["action"], rec=bad)
            self.assertEqual(self.starter.once("example"), ["refused"], bad)

    def test_a_start_not_spent_in_its_time_is_never_spent(self):
        self.queue()
        self.starter.once("example")
        self.now += deskstarter.START_SECONDS + 1
        self.assertFalse(self.starter.consume("example", RID))

    def test_a_record_that_is_not_an_owners_start_of_this_business_is_refused(self):
        for bad in (record(tenant="other"), record(role="member"), record(request_id="dsr_" + "b" * 24), record(v=2)):
            self.queue(rec=bad)
            self.assertEqual(self.starter.once("example"), ["refused"], bad)
        self.queue(sig="none")
        self.assertEqual(self.starter.once("example"), ["refused"])
        self.assertEqual(self.github.dispatches(), [])
        self.assertTrue(all(s[1]["state"] == "refused" for s in self.relay.said))

    def test_github_refusing_the_dispatch_refuses_the_request(self):
        self.github.dispatch = 422
        self.queue()
        self.assertEqual(self.starter.once("example"), ["refused"])
        self.assertFalse(self.starter.consume("example", RID))
        self.assertEqual(self.relay.said[-1][1]["state"], "refused")

    def test_an_app_without_actions_write_says_so_and_the_owners_step(self):
        """An events App made from the old manifest: the token is refused (422), or the dispatch is (403). Never silent."""
        want = "The events App needs Actions write: run bromigos connect github --company example --events and approve its new permissions."
        real = self.github.__call__

        def no_grant(method, url, headers, body, timeout):
            if url.endswith("/access_tokens"):
                self.github.calls.append((method, url, "", None))
                return 422, {}, b'{"message":"permissions"}'
            return real(method, url, headers, body, timeout)

        self.starter.send = no_grant
        self.queue()
        self.assertEqual(self.starter.once("example"), ["refused"])
        self.assertEqual(self.relay.said[-1], (RID, {"schema": 1, "state": "refused", "line": want}))
        # the token minted, the dispatch refused for want of the permission
        self.starter.send = self.github
        self.github.dispatch = 403
        self.queue()
        self.assertEqual(self.starter.once("example"), ["refused"])
        self.assertEqual(self.relay.said[-1][1]["line"], want)
        self.assertEqual(self.github.dispatches()[-1][1], f"/repos/{REPO}/actions/workflows/desk.yml/dispatches")
        # no App at all
        self.assertEqual(deskstarter.app_line("example", "no_app"),
                         "This company has no events App in the lab yet: run bromigos connect github --company example --events.")

    def test_a_stop_reaches_a_running_desk_only(self):
        self.queue("stop")
        self.assertEqual(self.starter.once("example"), ["refused"], "no desk running")
        self.assertEqual(self.relay.said[-1][1]["line"], "VECTOR's desk isn't running: there is nothing to stop.")
        # the desk asks every 15 s: it is running
        self.assertIsNone(self.starter.desk_asks("example"))
        self.queue("stop")
        self.assertEqual(self.starter.once("example"), ["told"])
        self.assertEqual(self.starter.desk_asks("example"), RID)
        self.assertFalse(self.starter.desk_stopping("example", "dsr_" + "c" * 24))
        self.assertTrue(self.starter.desk_stopping("example", RID))
        self.assertEqual(self.relay.said[-1][1]["state"], "done")
        self.assertIsNone(self.starter.desk_asks("example"), "told once")
        # a desk quiet for longer than LIVE_DESK_SECONDS is not running
        self.now += deskstarter.LIVE_DESK_SECONDS + 1
        self.queue("stop")
        self.assertEqual(self.starter.once("example"), ["refused"])
        self.assertEqual(self.github.dispatches(), [], "a stop never dispatches")

    def test_a_start_whose_run_failed_before_its_ticket_is_refused_with_the_runs_error(self):
        """2026-12-09, run 48357204002: the prepare job refused a sign-in 20 s in; `bromigos desk sign-in` waited on and the
        store kept "another start or stop is being carried out" for ten minutes. The broker reads the run and refuses the request."""
        runs, jobs, notes = [], [], []
        real = self.github.__call__

        def github(method, url, headers, body, timeout):
            path = url.replace("https://api.github.com", "")
            if method == "GET" and path.startswith(f"/repos/{REPO}/actions/workflows/desk.yml/runs?"):
                self.github.calls.append((method, path, "", None))
                return 200, {}, json.dumps({"workflow_runs": runs}).encode()
            if method == "GET" and path.startswith(f"/repos/{REPO}/actions/runs/77/jobs"):
                return 200, {}, json.dumps({"jobs": jobs}).encode()
            if method == "GET" and path.startswith(f"/repos/{REPO}/check-runs/88/annotations"):
                return 200, {}, json.dumps(notes).encode()
            return real(method, url, headers, body, timeout)

        self.starter.send = github
        rec = record(mode="sign_in")
        del rec["date"]
        self.queue(rec=rec)
        self.assertEqual(self.starter.once("example"), ["dispatched"])
        self.relay.pending = []
        reads = lambda: [c for c in self.github.calls if "/desk.yml/runs?" in c[1]]  # noqa: E731
        self.assertEqual(reads(), [], "not read in the pass that dispatched")
        at = deskstarter._iso(NOW + 2)
        self.now += deskstarter.WATCH_SECONDS
        runs[:] = [{"id": 76, "display_title": "desk 2026-12-03", "created_at": at, "status": "completed", "conclusion": "failure"},
                   {"id": 77, "display_title": "desk sign-in", "created_at": at, "status": "in_progress", "conclusion": None}]
        self.assertEqual(self.starter.watch("example"), [], "still running; another kind of run's failure is not this start's")
        self.assertIn("event=workflow_dispatch", reads()[-1][1])
        runs[1].update(status="completed", conclusion="failure")
        jobs[:] = [{"id": 88, "name": "Prepare the call", "conclusion": "failure",
                    "steps": [{"name": "The call, its page and what earlier calls left", "conclusion": "failure"}]}]
        notes[:] = [{"annotation_level": "failure", "message": "bromigos-lab-events[bot] may start VECTOR's desk only for an owner's start "
                                                              "from the app, and its request is another company's."},
                    {"annotation_level": "failure", "message": "Process completed with exit code 1."}]
        self.assertEqual(self.starter.watch("example"), [], "read at most every WATCH_SECONDS")
        self.now += deskstarter.WATCH_SECONDS
        self.assertEqual(self.starter.watch("example"), [RID])
        self.assertEqual(self.relay.said[-1], (RID, {"schema": 1, "state": "refused", "line":
                         "VECTOR's desk didn't start: its run failed in Prepare the call: bromigos-lab-events[bot] may start VECTOR's desk "
                         "only for an owner's start from the app, and its request is another company's."}))
        self.assertLessEqual(len(self.relay.said[-1][1]["line"]), 200)
        self.assertFalse(self.starter.consume("example", RID), "a refused start has no ticket")
        self.now += deskstarter.WATCH_SECONDS
        n = len(reads())
        self.assertEqual(self.starter.watch("example"), [])
        self.assertEqual(len(reads()), n, "watched no more")

    def test_a_start_whose_ticket_was_spent_is_watched_no_more(self):
        self.queue()
        self.starter.once("example")
        self.assertTrue(self.starter.consume("example", RID))
        self.now += deskstarter.WATCH_SECONDS * 3
        self.assertEqual(self.starter.watch("example"), [])
        self.assertEqual([c for c in self.github.calls if "/desk.yml/runs?" in c[1]], [])
        self.assertEqual(self.starter.watched, {})


class Switch(unittest.TestCase):
    def test_off_by_default_on_by_the_business_and_nothing_else(self):
        off = relay.parse_events_config(json.dumps({"businesses": {"example": {"sources": []}}}), {"example"})
        self.assertEqual(off.starters, ())
        on = relay.parse_events_config(json.dumps({"businesses": {"example": {"sources": [], "desk_starter": True}}}), {"example"})
        self.assertEqual((on.starters, on.keepers), (("example",), ()), "its own switch, not the tick keeper's")
        with self.assertRaises(relay.EventsConfigError):
            relay.parse_events_config(json.dumps({"businesses": {"example": {"sources": [], "desk_starter": "yes"}}}), {"example"})


if __name__ == "__main__":
    unittest.main()
