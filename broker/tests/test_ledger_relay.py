"""The engine's ledgers through the broker (docs/sessions.md, "The ledgers in
the store"): `POST /v1/sessions/ledger` takes the session store's
run's identity (or the tick's) and relays the lines to the store's
`/v1/ledger/lines` with the relay's writer token, the business the identity
names, and the writer stamped from the token (its workflow file and run),
never from the body; `POST /v1/sessions/ledger/read` relays a read back.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import REPO, claims, sessions_claims, sign, tick_claims  # noqa: E402
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


LINE = {"key": "gh-101", "comment_id": 101, "mirror_issue": 40, "month": "2026-12", "author": "github-actions[bot]", "at": "2026-12-01T10:00:05Z",
        "body": "<!-- agent-run kind=start repo=app issue=7 epoch=20261201T100000Z run=4601 -->\napp#7: started"}
CHECK = {"months": ["2026-11", "2026-12"], "mirror": 1, "held": 0, "missing": 1, "sent": 1, "failed": 0, "extra": 0, "differs": 0, "watermark": 101}


class Ledger(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            if url.endswith("/v1/ledger/read"):
                return 200, json.dumps({"schema": 1, "ledger": "runs", "lines": [dict(LINE, seq=1)], "next": 1, "more": False, "check": {}}).encode()
            lines = json.loads(body)["lines"]
            return 200, json.dumps({"schema": 1, "ledger": "runs", "results": [{"key": l["key"], "result": "kept", "seq": 1} for l in lines]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def post(self, path, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.12", raw)

    def test_the_writer_is_stamped_from_the_token(self):
        status, raw = self.post("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": [LINE], "check": CHECK}, sign(sessions_claims()))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["results"][0]["result"], "kept")
        (call,) = self.calls
        self.assertTrue(call["url"].endswith("/v1/ledger/lines"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        sent = json.loads(call["body"])
        self.assertEqual(sent["writer"], {"workflow": "sessions-tick.yml", "run": 999101})
        self.assertEqual((sent["lines"], sent["check"]), ([LINE], CHECK))
        line = [entry for entry in self.lines if entry.get("event") == "sessions_ledger"][-1]
        self.assertEqual((line["decision"], line["lines"], line["kept"], line["checked"]), ("relayed", 1, 1, True))
        self.assertNotIn("agent-run", json.dumps(line), "the log has counts, never a line")
        self.post("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": [LINE]}, sign(tick_claims()))
        self.assertEqual(json.loads(self.calls[-1]["body"])["writer"], {"workflow": "tick.yml", "run": 999001})

    def test_a_body_that_names_its_own_writer_is_refused(self):
        forged = {"schema": 1, "ledger": "runs", "lines": [LINE], "writer": {"workflow": "tick.yml", "run": 1}}
        self.assertEqual(self.post("/v1/sessions/ledger", forged, sign(sessions_claims()))[0], 400)
        self.assertEqual(self.calls, [])

    def test_only_those_identities_and_the_shape(self):
        self.assertEqual(self.post("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": [LINE]}, sign(claims()))[0], 403)
        for bad in (b"[1]", {"ledger": "runs", "lines": [LINE]}, {"schema": 1, "ledger": "Plan cost", "lines": [LINE]}, {"schema": 1, "ledger": "runs"}):
            self.assertEqual(self.post("/v1/sessions/ledger", bad, sign(sessions_claims()))[0], 400, bad)
        self.assertEqual(self.calls, [], "nothing reached the store")
        self.assertEqual(self.broker.handle("GET", "/v1/sessions/ledger", {"authorization": f"Bearer {sign(tick_claims())}"}, "x")[0], 405)

    def test_a_read_goes_as_it_came(self):
        ask = {"schema": 1, "ledger": "runs", "months": ["2026-12"], "keys_only": True}
        status, raw = self.post("/v1/sessions/ledger/read", ask, sign(tick_claims()))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["lines"][0]["key"], "gh-101")
        self.assertTrue(self.calls[-1]["url"].endswith("/v1/ledger/read"))
        self.assertEqual(json.loads(self.calls[-1]["body"]), ask)
        self.assertEqual(self.post("/v1/sessions/ledger/read", {"schema": 1, "ledger": "plan-cost", "months": ["2026-12"]}, sign(tick_claims()))[0], 400)
        self.assertEqual(self.post("/v1/sessions/ledger/read", ask, sign(claims()))[0], 403)

    def test_limits_and_routes(self):
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/ledger"), broker.MAX_LEDGER_BYTES)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/ledger/read"), broker.MAX_LEDGER_READ_BYTES)
        for route in ("/v1/sessions/ledger", "/v1/sessions/ledger/read"):
            self.assertIn(route, broker.SESSIONS_ROUTES)

    def test_an_older_store(self):
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, lambda url, headers, body, timeout: (404, b"{}"))
        status, answer = self.post("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": [LINE]}, sign(sessions_claims()))
        self.assertEqual(status, 502)
        self.assertIn("older", answer["error"])


class LedgersJob(Ledger):
    """Slice 4: a work, review or schedule run's `ledgers` job (identity
    only, environment `agents`) may read the ledgers back, and nothing else."""

    def ledgers_claims(self, workflow="work.yml", **more):
        ref = f"{REPO}/.github/workflows/{workflow}@refs/heads/main"
        base = {"sub": f"repo:{REPO}:environment:agents", "environment": "agents", "workflow_ref": ref, "job_workflow_ref": ref, **more}
        made = claims(**base)
        if base["environment"] is None:
            made.pop("environment", None)
        return sign(made)

    def test_it_reads_for_each_of_the_three_workflows(self):
        ask = {"schema": 1, "ledger": "runs", "months": ["2026-12"]}
        for workflow in ("work.yml", "review.yml", "schedule.yml"):
            self.assertEqual(self.post("/v1/sessions/ledger/read", ask, self.ledgers_claims(workflow))[0], 200, workflow)

    def test_it_never_writes_and_nothing_else_reads_this_way(self):
        self.assertEqual(self.post("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": [LINE]}, self.ledgers_claims())[0], 403)
        ask = {"schema": 1, "ledger": "runs", "months": ["2026-12"]}
        for why, token in {"an account's environment": sign(claims()), "no environment": self.ledgers_claims(environment=None),
                           "another workflow": self.ledgers_claims("heartbeat.yml"), "a push": self.ledgers_claims(event_name="push"),
                           "a hosted runner": self.ledgers_claims(runner_environment="github-hosted")}.items():
            self.assertEqual(self.post("/v1/sessions/ledger/read", ask, token)[0], 403, why)
        self.assertEqual(self.post("/v1/sessions/events", {"schema": 1, "events": []}, self.ledgers_claims())[0], 403, "no other session route")
        self.assertIn(broker.LEDGER_READ_ROUTE, broker.SESSIONS_ROUTES)


class Runs(SessionCase):
    """The control repository's completed runs, kept once: the session store's
    run (or the tick) keeps them, a `ledgers` job only reads them, and a body
    naming another repository is refused."""

    def setUp(self):
        super().setUp()

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            return 200, json.dumps({"schema": 1, "repo": "control", "runs": [], "results": []}).encode()


        self.calls = []
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    post = Ledger.post

    def test_kept_by_the_session_store_s_run_and_read_by_a_ledgers_job(self):
        repo = self.broker.settings.businesses[0].repository.split("/", 1)[1]
        body = {"schema": 1, "repo": repo, "runs": [{"id": 1, "status": "completed"}]}
        self.assertEqual(self.post("/v1/sessions/runs", body, sign(sessions_claims()))[0], 200)
        self.assertTrue(self.calls[-1]["url"].endswith("/v1/runs/keep"))
        self.assertEqual(self.post("/v1/sessions/runs/read", {"schema": 1, "repo": repo, "ids": [1]}, LedgersJob.ledgers_claims(LedgersJob))[0], 200)
        self.assertTrue(self.calls[-1]["url"].endswith("/v1/runs/read"))
        self.assertEqual(self.post("/v1/sessions/runs", body, LedgersJob.ledgers_claims(LedgersJob))[0], 403, "a ledgers job never writes")

    def test_another_repository_is_refused(self):
        self.assertEqual(self.post("/v1/sessions/runs", {"schema": 1, "repo": "someone-else", "runs": []}, sign(sessions_claims()))[0], 400)
        self.assertEqual(self.post("/v1/sessions/runs/read", {"schema": 1, "repo": "someone-else", "ids": [1]}, sign(tick_claims()))[0], 400)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/runs"), broker.MAX_RUNS_BYTES)
        for route in ("/v1/sessions/runs", "/v1/sessions/runs/read"):
            self.assertIn(route, broker.SESSIONS_ROUTES)


if __name__ == "__main__":
    unittest.main()
