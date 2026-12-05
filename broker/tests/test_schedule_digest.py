"""An owners-only schedule's digest into the session store (POST
/v1/schedule/digest; docs/schedules.md, "Owners only"): the
`keep` job's identity alone (the observe job's: schedule.yml, environment
`agents`), once per token, the run and attempt from the token and never the
body, relayed with the broker's writer token; nothing of the text in the log.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import Case, FakeStore, sign, tick_claims  # noqa: E402
from test_observe import observe_claims  # noqa: E402

SECRET_LINE = "Spend yesterday: $812.50, margin 41%."


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class ScheduleDigest(Case):
    URL = "http://session-store.session-store:8091/v1/append"
    WRITER = "w" + "0123456789abcdef" * 4

    def setUp(self):
        super().setUp()
        self.token_file = os.path.join(self.dir.name, "writer_broker")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(self.WRITER + "\n")
        self.store_side = FakeStore(answer=json.dumps({"schema": 1, "status": "written"}).encode())
        self.broker.sessions = broker.SessionsRelay(self.URL, self.token_file, self.store_side)

    def keep(self, body=None, token=None):
        self.now += 1
        body = body if body is not None else {"schema": 1, "schedule": "cost-guard", "title": "Cost guard: 2026-11-27", "body": SECRET_LINE,
                                              "digest_url": "https://github.com/example-org/control/issues/7"}
        token = token if token is not None else sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", "/v1/schedule/digest", {"authorization": f"Bearer {token}"}, "192.0.2.41", raw)

    def test_relayed_with_the_tokens_run_and_the_brokers_writer(self):
        status, answer = self.keep()
        self.assertEqual((status, answer["status"]), (200, "written"), self.lines[-1])
        call = self.store_side.calls[-1]
        sent = json.loads(call["body"])
        self.assertEqual(call["url"], "http://session-store.session-store:8091/v1/schedule/digest")
        self.assertEqual((call["headers"]["Session-Tenant"], call["headers"]["Authorization"]), ("example", f"Bearer {self.WRITER}"))
        self.assertEqual((sent["schedule"], sent["run_id"], sent["run_attempt"], sent["body"]), ("cost-guard", 888001, 1, SECRET_LINE))
        self.assertNotIn("812", json.dumps(self.lines), "never the text in the log")

    def test_the_body_never_names_the_run_or_another_business(self):
        for extra in ({"run_id": 1}, {"run_attempt": 2}, {"tenant": "other"}, {"business": "other"}):
            body = {"schema": 1, "schedule": "cost-guard", "title": "t", "body": "b", **extra}
            self.assertEqual(self.keep(body)[0], 400, extra)
        for body in ({"schema": 1, "schedule": "../x", "title": "t", "body": "b"}, {"schema": 1, "schedule": "cost-guard", "title": "a\nb", "body": "b"},
                     {"schema": 1, "schedule": "cost-guard", "title": "t", "body": ""}, {"schema": 2, "schedule": "cost-guard", "title": "t", "body": "b"},
                     {"schema": 1, "schedule": "cost-guard", "title": "t", "body": "b", "digest_url": "http://elsewhere/x"},
                     {"schema": 1, "schedule": "cost-guard", "title": "t", "body": "x" * (broker.MAX_SCHEDULE_DIGEST_CHARS + 1)}):
            self.assertEqual(self.keep(body)[0], 400, str(body)[:80])
        self.assertEqual(self.store_side.calls, [], "nothing reached the store")

    def test_only_the_schedule_jobs_identity_and_once(self):
        for why, token in {"the tick": sign(tick_claims()), "an account's environment": sign(observe_claims(environment="agent-account-1")),
                           "another workflow": sign(observe_claims(workflow_ref=test_broker.WORK, job_workflow_ref=test_broker.WORK)),
                           "a stranger's key": sign(observe_claims(), key="stranger")}.items():
            self.assertEqual(self.keep(token=token)[0], 403, why)
        self.assertEqual(self.store_side.calls, [])
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.keep(token=token)[0], 200)
        self.assertEqual(self.keep(token=token)[0], 403, "a token once")
        self.assertEqual(len(self.store_side.calls), 1)

    def test_the_stores_refusal_passes_through(self):
        self.store_side.status, self.store_side.answer = 409, json.dumps({"error": {"code": "not_owners_only"}}).encode()
        status, answer = self.keep()
        self.assertEqual((status, answer["error"]["code"]), (409, "not_owners_only"))
        self.broker.sessions = broker.SessionsRelay("", "", self.store_side)
        self.assertEqual(self.keep()[0], 404)


if __name__ == "__main__":
    unittest.main()
