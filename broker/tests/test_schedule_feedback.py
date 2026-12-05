"""A scheduled job's window of the owners' feedback (POST
/v1/schedule/feedback; docs/schedules.md, "Feedback"): read only,
the observe job's identity alone (schedule.yml, environment `agents`), once
per token, the company from the token and never the body, relayed with the
broker's writer token; counts for any job, the owners' words only for an
owners-only job; the store's answer held to its shape; nothing of the words
in the log.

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

OWNERS_WORDS = "Stop filing theme tickets for tools nobody uses."


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def answer(days=7, words=False, targets=None, **over):
    targets = targets if targets is not None else [
        {"kind": "schedule", "ref": "roadmap-planner", "up": 0, "down": 2, "comments_given": 1, "last_at": "2026-12-01T08:00:00Z", "title": None,
         "issue": None, **({"comments": [{"rating": "down", "text": OWNERS_WORDS, "at": "2026-12-01T08:00:00Z"}]} if words else {})},
        {"kind": "session", "ref": "GS-12", "up": 1, "down": 0, "comments_given": 0, "last_at": "2026-11-30T08:00:00Z", "title": "Theme for <kitty>",
         "issue": "example-org/app#12", **({"comments": []} if words else {})}]
    document = {"schema": 1, "from": "2026-11-24T09:00:00Z", "to": "2026-12-01T09:00:00Z", "days": days, "comments": words,
                "totals": {"up": 1, "down": 2, "comments_given": 1}, "targets": targets, "more": False}
    document.update(over)
    return json.dumps(document).encode()


class ScheduleFeedback(Case):
    URL = "http://session-store.session-store:8091/v1/append"
    WRITER = "w" + "0123456789abcdef" * 4

    def setUp(self):
        super().setUp()
        self.token_file = os.path.join(self.dir.name, "writer_broker")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(self.WRITER + "\n")
        self.store_side = FakeStore(answer=answer())
        self.broker.sessions = broker.SessionsRelay(self.URL, self.token_file, self.store_side)

    def read(self, body=None, token=None):
        self.now += 1
        body = body if body is not None else {"schema": 1, "schedule": "roadmap-planner", "days": 7}
        token = token if token is not None else sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        status, out = self.broker.handle("POST", "/v1/schedule/feedback", {"authorization": f"Bearer {token}"}, "192.0.2.41", raw)
        return status, (json.loads(out) if isinstance(out, bytes) else out)

    def test_counts_for_a_members_job_relayed_as_the_tokens_company(self):
        status, document = self.read()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual([t["ref"] for t in document["targets"]], ["roadmap-planner", "GS-12"])
        self.assertEqual(document["targets"][1]["title"], "Theme for <kitty>", "escaped on the wire, the same text once parsed")
        call = self.store_side.calls[-1]
        self.assertEqual(call["url"], "http://session-store.session-store:8091/v1/schedule/feedback")
        self.assertEqual((call["headers"]["Session-Tenant"], call["headers"]["Authorization"]), ("example", f"Bearer {self.WRITER}"))
        self.assertEqual(json.loads(call["body"]), {"schema": 1, "days": 7, "comments": False}, "a members job never asks for the words")
        self.assertEqual(self.lines[-1]["decision"], "served")

    def test_the_owners_words_only_for_an_owners_only_job_and_never_in_the_log(self):
        self.store_side.answer = answer(words=True)
        status, document = self.read({"schema": 1, "schedule": "roadmap-planner", "days": 7, "audience": "owners"})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(json.loads(self.store_side.calls[-1]["body"])["comments"], True)
        self.assertEqual(document["targets"][0]["comments"][0]["text"], OWNERS_WORDS)
        self.assertNotIn("theme tickets", json.dumps(self.lines), "never the words in the log")
        self.assertNotIn("kitty", json.dumps(self.lines), "nor a title")

    def test_a_store_answer_with_words_nobody_asked_for_is_refused(self):
        self.store_side.answer = answer(words=True)
        status, document = self.read()
        self.assertEqual(status, 502, "the words came back to a members job: refused, nothing passed on")
        self.assertNotIn(OWNERS_WORDS, json.dumps(document))
        self.assertEqual(self.lines[-1]["reason"], "store_answer_window")

    def test_the_stores_answer_is_held_to_its_shape(self):
        too_many = [{"kind": "ghost", "ref": f"g{n}", "up": 1, "down": 0, "comments_given": 0, "last_at": "2026-12-01T08:00:00Z", "title": None,
                     "issue": None} for n in range(broker.MAX_FEEDBACK_TARGETS + 1)]
        long_words = [{"kind": "ghost", "ref": "g", "up": 0, "down": 1, "comments_given": 1, "last_at": "2026-12-01T08:00:00Z", "title": None,
                       "issue": None, "comments": [{"rating": "down", "text": "x" * (broker.MAX_FEEDBACK_COMMENT_CHARS + 1), "at": "2026-12-01T08:00:00Z"}]}]
        for why, raw, body in (
                ("another window", answer(days=8), None),
                ("an extra key", answer(sub="uid-owner"), None),
                ("who gave it, on a target", answer(targets=[{"kind": "ghost", "ref": "g", "up": 1, "down": 0, "comments_given": 0, "by": "uid-owner",
                                                              "last_at": "2026-12-01T08:00:00Z", "title": None, "issue": None}]), None),
                ("too many targets", answer(targets=too_many), None),
                ("a count that is not one", answer(targets=[{"kind": "ghost", "ref": "g", "up": -1, "down": 0, "comments_given": 0,
                                                              "last_at": "2026-12-01T08:00:00Z", "title": None, "issue": None}]), None),
                ("a comment past 500", answer(words=True, targets=long_words), {"schema": 1, "schedule": "roadmap-planner", "days": 7, "audience": "owners"}),
                ("not JSON", b"<html>", None)):
            self.store_side.answer = raw
            self.assertEqual(self.read(body)[0], 502, why)
        self.store_side.status, self.store_side.answer = 400, b'{"error": {"code": "bad_request"}}'
        self.assertEqual(self.read()[0], 502, "a refusal by the store is the broker's fault here")
        self.store_side.status = 503
        self.assertEqual(self.read()[0], 503)
        self.store_side.fail = "unreachable"
        self.assertEqual(self.read()[0], 503)

    def test_the_body_never_names_the_company_or_widens_the_window(self):
        for body in ({"schema": 1, "schedule": "roadmap-planner", "days": 7, "tenant": "other"},
                     {"schema": 1, "schedule": "roadmap-planner", "days": 7, "business": "other"},
                     {"schema": 1, "schedule": "roadmap-planner", "days": 7, "comments": True},
                     {"schema": 1, "schedule": "roadmap-planner", "days": 31}, {"schema": 1, "schedule": "roadmap-planner", "days": 0},
                     {"schema": 1, "schedule": "roadmap-planner", "days": True}, {"schema": 1, "schedule": "roadmap-planner", "days": "7"},
                     {"schema": 1, "schedule": "roadmap-planner", "days": 7, "audience": "everyone"},
                     {"schema": 1, "schedule": "../x", "days": 7}, {"schema": 1, "days": 7}, {"schema": 2, "schedule": "roadmap-planner", "days": 7},
                     b"not json"):
            self.assertEqual(self.read(body)[0], 400, str(body)[:80])
        self.assertEqual(self.read(b"{" + b" " * broker.MAX_SCHEDULE_FEEDBACK_BYTES + b"}")[0], 413)
        self.assertEqual(self.store_side.calls, [], "nothing reached the store")

    def test_only_the_schedule_jobs_identity_and_once(self):
        for why, token in {"the tick": sign(tick_claims()), "an account's environment": sign(observe_claims(environment="agent-account-1")),
                           "another workflow": sign(observe_claims(workflow_ref=test_broker.WORK, job_workflow_ref=test_broker.WORK)),
                           "a stranger's key": sign(observe_claims(), key="stranger")}.items():
            self.assertEqual(self.read(token=token)[0], 403, why)
        self.assertEqual(self.broker.handle("POST", "/v1/schedule/feedback", {}, "192.0.2.41", b"{}")[0], 403, "no token")
        self.assertEqual(self.broker.handle("GET", "/v1/schedule/feedback", {}, "192.0.2.41", b"")[0], 405)
        self.assertEqual(self.store_side.calls, [])
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.read(token=token)[0], 200)
        self.assertEqual(self.read(token=token)[0], 403, "a token once")
        self.assertEqual(len(self.store_side.calls), 1)

    def test_no_store_and_no_writer_token(self):
        self.broker.sessions = broker.SessionsRelay("", "", self.store_side)
        self.assertEqual(self.read()[0], 404)
        self.broker.sessions = broker.SessionsRelay(self.URL, os.path.join(self.dir.name, "missing"), self.store_side)
        self.assertEqual(self.read()[0], 503)
        self.assertEqual(self.store_side.calls, [])


if __name__ == "__main__":
    unittest.main()
