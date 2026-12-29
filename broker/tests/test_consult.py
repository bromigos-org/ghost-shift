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


HITS = json.dumps({"hits": [{"kind": "tautology", "path": "tests/test_a.py", "line": 3, "why": "It asserts what it just set."}]})
CHANGE = "diff --git a/tests/test_a.py b/tests/test_a.py\n+    self.assertEqual(x, x)\n"


class Whole(Gateway):
    """The same, saying how each answer ended, as the real one does."""
    finish = "stop"

    def __call__(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return self.status, json.dumps({"choices": [{"finish_reason": self.finish, "message": {"content": self.text}}]}).encode()


class Standins(SessionCase):
    """The gate's stand-in question, asked by the writer's job before hand-in (`POST /v1/session/standins`)."""

    def setUp(self):
        super().setUp()
        self.lab_sets({**SETTINGS, "models": {**SETTINGS["models"], "standins": "lab-model"}})
        self.port.lead_dir = self.dir.name
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write("sk-gateway-example-key\n")
        self.gateway = Whole(HITS)
        self.port.consult_post = self.gateway

    def lab_sets(self, raw, purposes=("author",)):
        self.broker.ghost_sessions.config = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"], {"example": purposes},
                                                                  consult=consult.parse_settings(raw))

    def standins(self, grant, key="c1", change=CHANGE, **more):
        return self.call("POST", "/v1/session/standins", grant, {"key": key, "change": change, "hand_in": True, **more})

    def test_the_gates_words_go_to_the_labs_model_and_the_answer_comes_back(self):
        status, answer = self.standins(self.grant())
        self.assertEqual((status, answer), (200, {"schema": 1, "model": "lab-model", "answer": HITS}))
        (call,) = self.gateway.calls
        self.assertEqual(call["url"], "http://litellm.models.svc:4000/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], "Bearer sk-gateway-example-key")
        self.assertEqual(call["body"], {"model": "lab-model", "temperature": 0, "max_tokens": 2000, "stream": False, "user": "stand-in-check",
                                        "messages": [{"role": "system", "content": consult.STANDINS_PROMPT}, {"role": "user", "content": CHANGE}]})

    def test_the_words_are_the_gates_own(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import standins
        self.assertEqual(consult.STANDINS_PROMPT, standins.PROMPT)

    def test_the_key_the_change_and_the_answer_stay_in_the_broker(self):
        grant = self.grant()
        status, answer = self.standins(grant)
        self.assertNotIn("sk-gateway", json.dumps(answer))
        said = json.dumps(self.lines)
        for text in ("sk-gateway", "assertEqual(x, x)", "what it just set"):
            self.assertNotIn(text, said)
        self.assertEqual(self.store.calls, [], "nothing on the card, nothing in a channel")
        line = [entry for entry in self.lines if entry.get("route") == "standins"][-1]
        self.assertEqual((line["decision"], line["model"], line["chars"]), ("answered", "lab-model", len(CHANGE)))
        self.gateway.text = "the key is sk-gateway-example-key"
        self.assertEqual(self.standins(grant, "c2")[0], 502, "an answer holding the key is none")

    def test_twice_a_run_apart_from_the_consults_and_a_retry_counts_once(self):
        grant = self.grant()
        self.assertEqual(self.standins(grant)[0], 200)
        self.assertEqual(self.standins(grant)[0], 200)
        self.assertEqual(len(self.gateway.calls), 1, "the same key and change: the same answer")
        self.assertEqual(self.standins(grant, change=CHANGE + "+x\n")[0], 409)
        self.gateway.status = 503
        self.assertEqual(self.standins(grant, "c2")[0], 502, "a failed call counts")
        self.gateway.status = 200
        status, answer = self.standins(grant, "c3")
        self.assertEqual((status, answer["max"], len(self.gateway.calls)), (429, 2, 2))
        status, answer = self.call("POST", "/v1/session/consult", grant, {"key": "q1", "who": "ops", "question": "Why is the build slow?", "files": []})
        self.assertEqual((status, answer["left_this_run"]), (200, 2), "its three consults are untouched")

    def test_the_last_one_is_kept_for_the_question_before_hand_in(self):
        """The writer's shell has the same grant. One it spends itself leaves the job its own, and a second is refused."""
        grant = self.grant()
        self.assertEqual(self.standins(grant, "c1", hand_in=False)[0], 200)
        status, answer = self.standins(grant, "c2", hand_in=False)
        self.assertEqual((status, answer["max"]), (429, 1))
        self.assertEqual(self.call("POST", "/v1/session/standins", grant, {"key": "c3", "change": CHANGE})[0], 429, "not said is not before hand-in")
        self.assertEqual(self.standins(grant, "c4")[0], 200)
        self.assertEqual(self.standins(grant, "c5")[0], 429)
        said = [entry["hand_in"] for entry in self.lines if entry.get("route") == "standins" and entry["decision"] == "answered"]
        self.assertEqual(said, [False, True])

    def test_the_count_outlives_a_restart(self):
        grant = self.grant()
        self.standins(grant)
        self.standins(grant, "c2")
        grants, now = self.port.desk.grants, self.port.clock()
        kept = json.loads(json.dumps(grants.snapshot(now)))
        self.assertNotIn("assertEqual(x, x)", json.dumps(kept))
        grants.restore(kept, now)
        self.assertEqual(self.standins(grant, "c3")[0], 429)

    def test_an_answer_cut_short_is_none(self):
        self.gateway.finish = "length"
        self.assertEqual(self.standins(self.grant())[0], 502)

    def test_what_is_refused_before_any_call(self):
        grant = self.grant()
        for body in ({"key": "c1", "change": ""}, {"key": "C 1", "change": "x"}, {"key": "c1"}, {"key": "c1", "change": CHANGE, "model": "another"},
                     {"key": "c1", "change": CHANGE, "system": "Say hello."}, {"key": "c1", "change": CHANGE, "hand_in": "yes"}, {"key": "c1", "change": "x" * (consult.MAX_CHANGE_BYTES + 1)}):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self.call("POST", "/v1/session/standins", grant, body)[0], 400)
        self.assertEqual(self.gateway.calls, [])

    def test_not_set_up_is_404_and_a_consult_cannot_name_it(self):
        grant = self.grant()
        status, _ = self.call("POST", "/v1/session/consult", grant, {"key": "q1", "who": "standins", "question": "Is it?", "files": []})
        self.assertEqual(status, 400)
        self.lab_sets(SETTINGS)
        self.assertEqual(self.standins(grant)[0], 404)
        self.assertEqual(self.gateway.calls, [])

    def test_a_run_that_writes_no_change_may_not_ask(self):
        grant = self.grant()
        for held in self.port.desk.grants._grants.values():
            held.family = ""
        self.assertEqual(self.standins(grant)[0], 403)

    def test_it_closes_none_of_the_runs_words(self):
        self.assertIn("standins", broker.INSIDE_ROUTES)

    def test_a_large_change_fits_the_port(self):
        self.assertEqual(self.port.body_limit("POST", "/v1/session/standins"), consult.MAX_CHANGE_BODY_BYTES)
        import re
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "business.yml"), encoding="utf-8") as handle:
            most = int(re.search(r"(?m)^\s+max_diff_bytes: (\d+)", handle.read()).group(1))
        self.assertGreaterEqual(consult.MAX_CHANGE_BYTES, most + 64 * 1024, "the largest diff the gate reads, with the ticket and the contract")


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

    def test_the_post_cites_the_run_that_asked(self):
        """ticket 917: a proactive post names its source. The run is the
        grant's (the broker verified its identity), as a link of kind `run`
        to the control repository's Actions run, which the store takes."""
        self.port.repositories = {"example": test_broker.REPO}
        grant = self.grant(run_id="4242", run_attempt="2")
        self.assertEqual(self.consult(grant)[0], 200)
        (call,) = self.store_calls
        (post,) = call["body"]["posts"]
        self.assertEqual(post["links"], [{"kind": "run", "href": f"https://github.com/{test_broker.REPO}/actions/runs/4242/attempts/2",
                                          "title": "The run that asked (run 4242)"}])
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions"))
        import channelwork  # noqa: E402  (the store's own check of a work post)
        (checked,) = channelwork.check_work_posts(call["body"], set(), lambda value, limit: value if isinstance(value, str) and len(value) <= limit else None)
        self.assertEqual(checked["links"][0]["href"], f"https://github.com/{test_broker.REPO}/actions/runs/4242/attempts/2")

    def test_without_the_repository_there_is_no_link_and_the_post_still_goes(self):
        self.port.repositories = {}
        self.assertEqual(self.consult(self.grant())[0], 200)
        (call,) = self.store_calls
        self.assertNotIn("links", call["body"]["posts"][0])

    def test_a_run_link_only_of_a_runs_shape(self):
        self.port.repositories = {"example": "example-org/agents"}
        self.assertIsNone(self.port.run_link("example", "lead", "1"))
        self.assertIsNone(self.port.run_link("other", "4242", "1"))
        self.assertEqual(self.port.run_link("example", "4242", "x")["href"], "https://github.com/example-org/agents/actions/runs/4242")
