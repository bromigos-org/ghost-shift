"""A run's writer jobs write their ledger lines to the store first
(docs/sessions.md, "The store as the ledgers' record").

What these tests hold:

  * `POST /v1/sessions/ledger/write` takes only a job of work.yml,
    review.yml, schedule.yml, desk.yml or desk-finish.yml, on the default
    branch, dispatched, on the lab's runners, in exactly the `agents`
    environment; each token once; each ledger from its own workflows only;
    the writer stamped from the token, never the body (`Write`).
  * A model's job, an account's job, the tick and the session store's run
    are not taken by it, and a desk job's identity by no route that reads or
    copies (`Write`). A run on the lab's forge: test_forge_identity.py.
  * `POST /v1/sessions/ledger/source` takes the tick alone (`Source`).
  * A line is taken back by a schedule run's job with an identity token of its
    own and by the session store's run, each under its own name, and by the
    lead by its token on its own port; never by a pass, a writer, a model's
    job or the tick, and never under a name the request gives (`Revoke`).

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
from test_broker import REPO, REVIEW, SCHEDULE, WORK, claims, sessions_claims, sign, tick_claims  # noqa: E402
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


INTERVAL = {"source": "store", "from": "2026-12-20T00:00:00Z"}
LINE = {"key": "st-" + "a" * 32, "month": "2026-12", "author": "github-actions[bot]", "at": "2026-12-22T10:00:05Z",
        "body": "<!-- agent-run kind=finish repo=app issue=7 run=999401 -->\napp#7: done"}


def writer(workflow=WORK, **changes) -> dict:
    base = {"sub": f"repo:{REPO}:environment:agents", "environment": "agents", "workflow_ref": workflow, "job_workflow_ref": workflow,
            "event_name": "workflow_dispatch", "run_id": "999401"}
    base.update(changes)
    return claims(**base)


class Base(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout, method="POST"):
            if method == "GET":         # what the store set aside, for the doctor's reads: a store from before it
                return 404, b"{}"
            self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
            if url.endswith("/v1/ledger/revoke"):
                return 200, json.dumps({"schema": 1, "ledger": "reviews", "key": json.loads(body)["key"], "result": "revoked"}).encode()
            if url.endswith("/v1/ledger/source"):
                return 200, json.dumps({"schema": 1, "ledger": "waits", "result": "opened", "sources": []}).encode()
            lines = json.loads(body).get("lines") or []
            return 200, json.dumps({"schema": 1, "ledger": "runs", "results": [{"key": l["key"], "result": "kept", "seq": 1} for l in lines]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def post(self, path, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.13", raw)


class Write(Base):
    def test_a_writer_job_s_lines_with_its_run_stamped(self):
        for workflow, name, ledger in ((WORK, "work.yml", "runs"), (REVIEW, "review.yml", "accounts"), (SCHEDULE, "schedule.yml", "github_spend")):
            status, raw = self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": ledger, "lines": [LINE], "interval": INTERVAL}, sign(writer(workflow)))
            self.assertEqual(status, 200, workflow)
            call = self.calls[-1]
            self.assertTrue(call["url"].endswith("/v1/ledger/lines"))
            self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
            self.assertEqual(call["body"]["writer"], {"workflow": name, "run": 999401})
        line = [entry for entry in self.lines if entry.get("event") == "sessions_ledger_write"][-1]
        self.assertEqual((line["decision"], line["lines"], line["kept"]), ("relayed", 1, 1))
        self.assertNotIn("agent-run", json.dumps(line), "counts only")

    def test_only_the_agents_environment_exactly(self):
        for label, token in {"another environment": writer(environment="agents-write"),
                             "another case": writer(environment="Agents"),
                             "no environment": {k: v for k, v in writer().items() if k != "environment"},
                             "an account's": writer(environment="agent-account-1"),
                             "another branch": writer(ref="refs/heads/other", workflow_ref=WORK.replace("refs/heads/main", "refs/heads/other"),
                                                      job_workflow_ref=WORK.replace("refs/heads/main", "refs/heads/other")),
                             "called from another workflow": writer(workflow_ref=REVIEW),
                             "the tick": tick_claims(),
                             "the session store's run": sessions_claims(),
                             "another workflow": writer(f"{REPO}/.github/workflows/lead.yml@refs/heads/main"),
                             "a push": writer(event_name="push"),
                             "github's runners": writer(runner_environment="github-hosted")}.items():
            self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": INTERVAL}, sign(token))[0], 403, label)
        self.assertEqual(self.calls, [], "nothing reached the store")

    def test_each_token_once_and_the_writer_never_from_the_body(self):
        token = sign(writer())
        self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": INTERVAL}, token)[0], 200)
        self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": INTERVAL}, token)[0], 403, "replayed")
        dual = {"source": "dual", "from": "2026-12-21T00:00:00Z"}
        self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": dual}, sign(writer()))[0], 200)
        self.assertEqual(self.calls[-1]["body"]["interval"], dual, "passed on as it came")
        for bad in ({"schema": 1, "ledger": "runs", "lines": [LINE], "writer": {"workflow": "tick.yml", "run": 1}},
                    {"schema": 1, "ledger": "runs", "lines": [LINE]},
                    {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": {"source": "github", "from": "2026-12-21T00:00:00Z"}},
                    {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": {"source": "store"}},
                    {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": {"source": "store", "from": "yesterday"}},
                    {"schema": 1, "ledger": "runs", "lines": [LINE], "check": {}},
                    {"schema": 1, "ledger": "runs", "lines": []}, {"schema": 1, "ledger": "Runs", "lines": [LINE]}, b"[1]"):
            self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, bad, sign(writer()))[0], 400, bad)
        self.assertEqual(len(self.calls), 2)

    def test_the_question_where_a_ledger_is_written(self):
        """No line and a null interval: relayed as it came, answered by the store; for the run's own ledgers only."""
        ask = {"schema": 1, "ledger": "runs", "lines": [], "interval": None}
        self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, ask, sign(writer()))[0], 200)
        self.assertEqual((self.calls[-1]["body"]["lines"], self.calls[-1]["body"]["interval"], self.calls[-1]["body"]["writer"]["workflow"]), ([], None, "work.yml"))
        self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, dict(ask, ledger="waits"), sign(writer()))[0], 403)
        sent = len(self.calls)
        for bad in (dict(ask, interval=INTERVAL), dict(ask, lines=[LINE]), {k: v for k, v in ask.items() if k != "interval"}, dict(ask, lines=None)):
            self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, bad, sign(writer()))[0], 400, bad)
        self.assertEqual(len(self.calls), sent)
        # The tick asks and writes under an interval on its own route, which passes both on.
        for body in (ask, {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": INTERVAL}):
            self.assertEqual(self.post("/v1/sessions/ledger", body, sign(tick_claims()))[0], 200)
            self.assertEqual((self.calls[-1]["body"]["interval"], self.calls[-1]["body"]["writer"]["workflow"]), (body["interval"], "tick.yml"))

    def test_each_ledger_takes_its_own_workflows_only(self):
        def status(ledger, workflow):
            return self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": ledger, "lines": [LINE], "interval": INTERVAL}, sign(writer(workflow)))[0]
        desk = f"{REPO}/.github/workflows/desk.yml@refs/heads/main"
        self.assertEqual((status("runs", desk), status("accounts", desk), status("runs", REVIEW), status("reviews", desk)), (200, 403, 200, 200))
        # The tick's own ledgers, the edit-sensitive ones and one nobody knows take no line this way.
        for ledger in ("waits", "plan_cost", "schedule_events", "acts", "admin_proposals", "lead", "grants", "unstick", "nothing"):
            self.assertEqual(status(ledger, WORK), 403, ledger)
        self.assertEqual(len(self.calls), 3, "nothing refused reached the store")
        self.assertEqual({entry.get("reason") for entry in self.lines if entry.get("decision") == "refused"}, {"not_its_ledger"})

    def test_a_writer_identity_is_taken_by_no_route_of_the_tick_s_or_an_account_s(self):
        copy = {"key": "gh-101", "comment_id": 101, "mirror_issue": 40, "month": "2026-12", "author": "github-actions[bot]",
                "at": "2026-12-01T10:00:05Z", "body": "<!-- agent-run kind=start repo=app issue=7 run=999401 -->\napp#7: started"}
        # Each route with a request it takes from its own identity: the refusal is the identity's, never the body's.
        for route, body in (("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": [copy]}),
                            (broker.LEDGER_SOURCE_ROUTE, {"schema": 1, "ledger": "waits", "source": "dual"}),
                            ("/v1/sessions/events", {"schema": 1, "events": [{"key": "k1", "session": "fleet:app#7", "kind": "note", "at": "2026-12-01T10:00:05Z"}]}),
                            ("/v1/ticket", {"purpose": "author"})):
            self.assertEqual(self.post(route, body, sign(writer()))[0], 403, route)
        self.assertEqual(self.calls, [], "nothing reached the store")

    def test_limits(self):
        self.assertEqual(self.broker.body_limit("POST", broker.LEDGER_WRITE_ROUTE), broker.MAX_LEDGER_BYTES)
        self.assertEqual(self.broker.body_limit("POST", broker.LEDGER_SOURCE_ROUTE), broker.MAX_LEDGER_SOURCE_BYTES)
        self.assertEqual(self.broker.handle("GET", broker.LEDGER_WRITE_ROUTE, {"authorization": f"Bearer {sign(writer())}"}, "x")[0], 405)


class Source(Base):
    def test_the_tick_alone_opens_an_interval(self):
        status, raw = self.post(broker.LEDGER_SOURCE_ROUTE, {"schema": 1, "ledger": "waits", "source": "dual"}, sign(tick_claims()))
        self.assertEqual(status, 200)
        self.assertEqual(self.calls[-1]["body"], {"schema": 1, "ledger": "waits", "source": "dual", "writer": {"workflow": "tick.yml", "run": 999001}})
        for token in (sessions_claims(), writer(), claims()):
            self.assertEqual(self.post(broker.LEDGER_SOURCE_ROUTE, {"schema": 1, "ledger": "waits", "source": "dual"}, sign(token))[0], 403)
        for bad in ({"schema": 1, "ledger": "waits", "source": "lab"}, {"schema": 1, "ledger": "waits"},
                    {"schema": 1, "ledger": "waits", "source": "dual", "writer": {"workflow": "tick.yml", "run": 1}}):
            self.assertEqual(self.post(broker.LEDGER_SOURCE_ROUTE, bad, sign(tick_claims()))[0], 400, bad)
        self.assertEqual(len(self.calls), 1)


ASK = {"schema": 1, "ledger": "reviews", "key": "st-" + "a" * 32, "why": "approved the wrong commit"}


JOB = {**ASK, "job": "shift-doctor"}


class Revoke(Base):
    def test_who_asked_is_the_token_s(self):
        for token, body, by, who in ((writer(SCHEDULE), JOB, "doctor", "job shift-doctor, schedule.yml run 999401"), (sessions_claims(), ASK, "history", None)):
            self.assertEqual(self.post(broker.LEDGER_REVOKE_ROUTE, body, sign(token))[0], 200, by)
            call = self.calls[-1]
            self.assertTrue(call["url"].endswith("/v1/ledger/revoke"))
            self.assertEqual((call["headers"]["Session-Tenant"], call["body"]["by"]), ("example", by))
            self.assertEqual(call["body"]["who"], who or f"sessions-tick.yml run {sessions_claims()['run_id']}")
            self.assertEqual({k: v for k, v in call["body"].items() if k not in ("by", "who")}, ASK)

    def test_no_writer_no_model_s_job_no_account_s_no_tick_and_no_pass(self):
        value, _ = self.broker.run_passes.give("example", "github", REPO, "schedule.yml", "999401", "1", self.now, ("ledger",), None)
        self.assertEqual(self.post(broker.LEDGER_REVOKE_ROUTE, ASK, value)[0], 403, "a pass of that very run")
        for label, token in {"work": writer(), "review": writer(REVIEW), "the tick": tick_claims(), "an account's job": writer(SCHEDULE, environment="agent-account-1"),
                             "a model's job": {k: v for k, v in writer(SCHEDULE).items() if k != "environment"}, "a push": writer(SCHEDULE, event_name="push"),
                             "the session store's run in an environment": sessions_claims(environment="agents"),
                             "github's runners": writer(SCHEDULE, runner_environment="github-hosted")}.items():
            self.assertEqual(self.post(broker.LEDGER_REVOKE_ROUTE, ASK, sign(token))[0], 403, label)
        self.assertEqual(self.calls, [])

    def test_each_token_once_and_nobody_says_who_they_are(self):
        for claims_of, body in ((lambda: writer(SCHEDULE), JOB), (sessions_claims, ASK)):
            token = sign(claims_of())
            self.assertEqual((self.post(broker.LEDGER_REVOKE_ROUTE, body, token)[0], self.post(broker.LEDGER_REVOKE_ROUTE, body, token)[0]), (200, 403))
        sent = len(self.calls)
        for bad in ({**JOB, "by": "founder"}, {**JOB, "who": "x"}, {k: v for k, v in JOB.items() if k != "why"}, {**JOB, "why": 5}, {**JOB, "ledger": "Reviews"}, {**JOB, "schema": True}, b"[1]",
                    ASK, {**JOB, "job": ""}, {**JOB, "job": "a, founder"}, {**JOB, "job": 5.5}, {**JOB, "job": "x" * 50}):
            self.assertEqual(self.post(broker.LEDGER_REVOKE_ROUTE, bad, sign(writer(SCHEDULE)))[0], 400, bad)
        self.assertEqual(self.post(broker.LEDGER_REVOKE_ROUTE, JOB, sign(sessions_claims()))[0], 400, "the session store's run is no job")
        self.assertEqual(len(self.calls), sent)
        self.assertEqual(self.broker.body_limit("POST", broker.LEDGER_REVOKE_ROUTE), broker.MAX_LEDGER_REVOKE_BYTES)
        self.assertEqual(self.broker.handle("GET", broker.LEDGER_REVOKE_ROUTE, {"authorization": f"Bearer {sign(writer(SCHEDULE))}"}, "x")[0], 405)

    def test_the_lead_by_its_own_token_on_its_own_port(self):
        os.makedirs(os.path.join(self.dir.name, "example"), exist_ok=True)
        with open(os.path.join(self.dir.name, "example", broker.LEAD_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(test_broker.LEAD_TOKEN + "\n")

        def lead(token=test_broker.LEAD_TOKEN, body=ASK, revoke=self.broker.lead_ledger_revoke, path=broker.LEAD_REVOKE_ROUTE):
            port = broker.LeadPort(queue=self.broker.lead, feeds=self.broker.feeds, businesses=("example",), accounts_dir=self.dir.name, clock=lambda: self.now,
                                   log=lambda **f: self.lines.append(f), revoke=revoke)
            return port.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.20", json.dumps(body).encode())[0]
        self.assertEqual(lead(), 200)
        self.assertEqual((self.calls[-1]["headers"]["Session-Tenant"], self.calls[-1]["body"]["by"], self.calls[-1]["body"]["who"]), ("example", "lead", "the lead"))
        self.assertEqual((lead(token="x" * len(test_broker.LEAD_TOKEN)), lead(body={**ASK, "by": "founder"}), lead(path=broker.LEAD_REVOKE_ROUTE + "?a=1"), lead(revoke=None)), (403, 400, 400, 404))
        self.assertEqual(self.post(broker.LEDGER_REVOKE_ROUTE, ASK, test_broker.LEAD_TOKEN)[0], 403, "never on the jobs' port")
        self.assertEqual(self.broker.handle("POST", broker.LEAD_REVOKE_ROUTE, {"authorization": f"Bearer {test_broker.LEAD_TOKEN}"}, "x", json.dumps(ASK).encode())[0], 404)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
