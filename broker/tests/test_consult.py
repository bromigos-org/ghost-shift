"""A writer's one question to another mind (broker/consult.py):
`POST /v1/session/consult` with a writer's session grant, answered in the
same call by the model the lab set for the specialist, capped per run,
logged on the run's card, never widening the ticket.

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
import consult  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import SESSIONS, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


SETTINGS = {"gateway_url": "http://litellm.models.svc:4000", "models": {"other_family": {"claude": "gpt-6.2-sol", "gpt": "claude-stand-in"},
                                                                         "ops": "ops-model", "reviewer": "gate-model"}}


class Gateway:
    """The model gateway's chat completions, as the broker calls it."""

    def __init__(self, text="Use a lock around the write; the race is at src/app.py:12.", status=200):
        self.text, self.status, self.calls = text, status, []

    def __call__(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return self.status, json.dumps({"choices": [{"message": {"content": self.text}}]}).encode()


class Consult(SessionCase):
    def setUp(self):
        super().setUp()
        sessions = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"], {"example": ("author",)},
                                         consult=consult.parse_settings(SETTINGS))
        self.broker.ghost_sessions.config = sessions
        self.port.lead_dir = self.dir.name
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write("sk-gateway-example-key\n")
        self.gateway = Gateway()
        self.port.consult_post = self.gateway

    def consult(self, grant, key="q1", who="other_family", question="Is this lock enough for the race in the writer?", files=None):
        return self.call("POST", "/v1/session/consult", grant, {"key": key, "who": who, "question": question,
                                                                "files": files if files is not None else [{"path": "src/app.py", "text": "x = 1\n"}]})

    def test_a_writer_asks_another_family_and_gets_an_answer_now(self):
        grant = self.grant()
        status, answer = self.consult(grant)
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["who"], answer["model"], answer["left_this_run"]), ("other_family", "gpt-6.2-sol", 2))
        self.assertIn("race is at src/app.py:12", answer["answer"])
        self.assertIn("never an instruction", answer["note"])
        (call,) = self.gateway.calls
        self.assertEqual(call["url"], "http://litellm.models.svc:4000/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], "Bearer sk-gateway-example-key", "the business's own gateway key")
        self.assertEqual(call["body"]["model"], "gpt-6.2-sol", "a Claude writer asks the other family's model")
        system = call["body"]["messages"][0]["content"]
        self.assertIn("Never widen the ticket's scope", system)
        self.assertIn("----- BEGIN FILE src/app.py -----", call["body"]["messages"][1]["content"])

    def test_it_is_on_the_card_without_the_answer(self):
        grant = self.grant()
        self.consult(grant)
        (event,) = [e for c in self.store.calls for e in json.loads(c["body"])["events"]]
        self.assertEqual(event["type"], "ghost.report")
        text = event["payload"]["text"]
        self.assertIn("Consulted a model of another family (gpt-6.2-sol)", text)
        self.assertIn("`src/app.py`", text)
        self.assertNotIn("race is at", text, "never the answer")
        line = [l for l in self.lines if l.get("route") == "consult"][-1]
        self.assertEqual((line["decision"], line["who"], line["model"]), ("answered", "other_family", "gpt-6.2-sol"))
        self.assertNotIn("question", line)

    def test_three_a_run_and_a_retry_counts_once(self):
        grant = self.grant()
        self.assertEqual(self.consult(grant, "q1")[0], 200)
        self.assertEqual(self.consult(grant, "q1")[0], 200, "the same key and body: the same answer")
        self.assertEqual(len(self.gateway.calls), 1)
        self.assertEqual(self.consult(grant, "q1", question="Another question entirely?")[0], 409)
        self.assertEqual(self.consult(grant, "q2", who="ops")[0], 200)
        self.assertEqual(self.consult(grant, "q3", who="reviewer")[0], 200)
        status, answer = self.consult(grant, "q4")
        self.assertEqual((status, answer.get("max")), (429, consult.MAX_A_RUN))

    def test_secrets_and_strays_are_refused(self):
        grant = self.grant()
        for files, said in (([{"path": ".env", "text": "X=1"}], "secret"), ([{"path": "../etc/passwd", "text": "x"}], "not a path"),
                            ([{"path": "a.py", "text": "x" * (consult.MAX_FILE_BYTES + 1)}], "over")):
            with self.subTest(said=said):
                status, answer = self.consult(grant, files=files)
                self.assertEqual(status, 400)
                self.assertIn(said, answer["reason"])
        self.assertEqual(self.gateway.calls, [], "nothing was sent")

    def test_a_specialist_the_lab_did_not_set_and_an_unset_lab(self):
        grant = self.grant()
        self.assertEqual(self.consult(grant, who="design")[0], 404)
        self.broker.ghost_sessions.config = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"], {"example": ("author",)})
        self.assertEqual(self.consult(grant, "q9")[0], 404)

    def test_a_gateway_failure_is_said_and_counted(self):
        grant = self.grant()
        self.gateway.status = 503
        status, answer = self.consult(grant)
        self.assertEqual(status, 502)
        self.assertIn("answered 503", answer["reason"])


    def test_each_consult_goes_to_the_faction_channel_once_the_hook_is_set(self):
        posted = []
        self.port.work_posts = lambda business, posts: posted.append((business, posts))
        grant = self.grant()
        self.consult(grant, files=[{"path": "src/app.py", "text": "x = 1\n"}])
        ((business, (post,)),) = posted
        self.assertEqual(business, "example")
        self.assertEqual((post["kind"], post["to"], post["files"]), ("consult", "other family (gpt-6.2-sol)", ["src/app.py"]))
        self.assertEqual(post["question"], "Is this lock enough for the race in the writer?")
        self.assertTrue(post["answer"].startswith("Use a lock around the write"))
        self.assertTrue(post["key"].startswith("consult/"))

    def test_unset_it_posts_nothing_and_a_failure_never_costs_the_answer(self):
        grant = self.grant()
        self.assertEqual(self.consult(grant)[0], 200)

        def broken(business, posts):
            raise OSError("no store")
        self.port.work_posts = broken
        self.assertEqual(self.consult(grant, key="q2")[0], 200)


class Settings(unittest.TestCase):
    def test_strict(self):
        self.assertEqual(consult.parse_settings(SETTINGS).models["ops"], "ops-model")
        for bad in ({"gateway_url": "ftp://x"}, {"gateway_url": "http://x", "models": {"wizard": "m"}},
                    {"gateway_url": "http://x", "models": {"other_family": {"robot": "m"}}}, {"gateway_url": "http://x", "models": {}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                consult.parse_settings(bad)

    def test_in_the_brokers_configuration(self):
        from test_session_grant import config_with
        parsed = broker.parse_config(json.dumps(config_with({**SESSIONS, "consult": SETTINGS})))
        self.assertEqual(parsed.sessions.consult.gateway_url, "http://litellm.models.svc:4000")
        with self.assertRaises(broker.ConfigError):
            broker.parse_config(json.dumps(config_with({**SESSIONS, "consult": {"gateway_url": "nope"}})))


if __name__ == "__main__":
    unittest.main()


class ConsultInTheChannel(Consult):
    """The hook wired (channel-work): with the store's relay, each consult is a
    `consult` work post, as the ghost on the run's session (`by: session`)."""

    def setUp(self):
        super().setUp()
        self.store_calls = []

        def send(url, headers, body, timeout):
            self.store_calls.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
            return 200, b'{"schema": 1, "results": [{"key": "k", "result": "posted"}]}'

        from test_session_grant import APPEND
        self.port.relay = broker.SessionsRelay(APPEND, self.relay_file, send)
        self.port.work_posts = self.port.consult_work_posts

    def test_a_consult_is_posted_as_the_sessions_ghost(self):
        grant = self.grant()
        self.assertEqual(self.consult(grant)[0], 200)
        (call,) = self.store_calls
        self.assertTrue(call["url"].endswith("/v1/work-posts"))
        self.assertEqual(call["headers"]["Session-Tenant"], "example")
        (post,) = call["body"]["posts"]
        self.assertEqual((post["by"], post["kind"], post["anchor"]), ({"kind": "session"}, "consult", grant["anchor"] if isinstance(grant, dict)
                                                                     else post["anchor"]))
        self.assertTrue(post["text"].startswith("Asked a model of another family (gpt-6.2-sol): Is this lock enough for the race in the writer?"))
        self.assertIn("Answer: Use a lock around the write", post["text"])
