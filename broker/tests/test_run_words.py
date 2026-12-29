"""What the broker tells the store of an author's run (docs/sessions.md, "What a run may read of earlier runs")."""

from __future__ import annotations

import json
import os
import sys
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import broker  # noqa: E402
from test_broker import claims, setUpModule, sign  # noqa: E402,F401
from test_session_grant import ANCHOR, FakeStore, SessionCase  # noqa: E402

FACTS = {"author": True, "private": True, "open": True, "never_lab": True, "clear_of_judge": True}
WORDS = {"facts": FACTS, "powers": ["lab"], "took_up": ["7000001.1"]}
WORDS_URL = "/v1/ghost/words"


class Store(FakeStore):
    def __init__(self):
        super().__init__()
        self.words, self.away, self.row = [], False, True

    def __call__(self, method, url, headers, body, timeout):
        if url.endswith("/v1/ghost/calls"):
            return 200, b'{"schema": 1, "calls": []}'
        if not url.endswith(WORDS_URL):
            return super().__call__(method, url, headers, body, timeout)
        self.words.append((headers["Session-Run"], json.loads(body)))
        if self.away:
            raise broker.SessionsError("no_answer:x")
        return 200, json.dumps({"schema": 1, "closed": self.row}).encode()


class RunWords(SessionCase):
    def setUp(self):
        super().setUp()
        self.store = self.broker.ghost_sessions.send = Store()

    def ticket(self, words=WORDS, repository="example-org/App", issue=41, purpose="author", **changes):
        body = {"purpose": purpose, "session_anchor": ANCHOR, "repository": repository, "issue": issue, **({} if words is None else {"words": words})}
        return self.ask(sign(claims(**changes)), purpose, json.dumps(body).encode())

    def begun(self, **more):
        status, body = self.ticket(**more)
        self.assertEqual(status, 200, self.last())
        self.assertEqual(self.store.words, [], "nothing before the run takes its ticket")
        status, answer = self.redeem(body["ticket"])
        self.assertEqual(status, 200)
        return answer["session"]["grant"]

    def test_opened_with_the_grant_as_the_trusted_job_said_it(self):
        self.begun()
        ((run, said),) = self.store.words
        self.assertEqual(run, f"{claims()['run_id']}.{claims()['run_attempt']}")
        self.assertEqual(said, {"schema": 1, "open": {**WORDS, "repo": "app", "ticket": 41}})

    def test_no_run_is_given_the_list_of_pages_at_its_start(self):
        """It would mark every run as one that read the company's words, a reviewer's too, which has no web and no words to close."""
        def index(**more):
            body = {"purpose": "author", "session_anchor": ANCHOR, "repository": "example-org/App", "issue": 41, **more}
            self.number = getattr(self, "number", 7_300_000) + 1
            status, answer = self.ask(sign(claims(run_id=str(self.number))), "author", json.dumps(body).encode())
            self.assertEqual(status, 200, self.last())
            return self.redeem(answer["ticket"])[1]["session"].get("index")
        for more in ({}, {"words": WORDS}, {"web": True}):
            self.assertIs(index(**more), False)
        self.broker.egress.config = SimpleNamespace(web_small={"example": (1, 1)}, businesses={}, web={"example": (2, 2)})
        self.assertIs(index(), False)

    def test_a_run_that_said_nothing_has_none(self):
        self.begun(words=None)
        self.assertEqual(self.store.words, [])

    def test_anything_but_their_shape_makes_no_ticket(self):
        for n, words in enumerate(({}, {**WORDS, "more": 1}, {**WORDS, "facts": {"admin": True}}, {**WORDS, "facts": {"author": "yes"}}, {**WORDS, "powers": ["root"]},
                                   {**WORDS, "took_up": ["7"]}, {**WORDS, "took_up": "7.1"}, True)):
            self.assertEqual(self.ticket(words=words, run_id=str(7_200_000 + n))[0], 403, words)
            self.assertEqual(self.last()["reason"], "bad_words")

    def test_the_longest_request_is_taken(self):
        """As account_ticket.py sends it: with 20 runs it is past the 1 KiB of the other routes."""
        words = {"facts": {name: False for name in broker.WORD_FACTS}, "powers": list(broker.WORD_POWERS), "took_up": [f"{10 ** 18 - 1}.999"] * 20}
        self.assertIsNotNone(broker.run_words(words))
        body = json.dumps({"purpose": "session+media", "account": 99, "job": "implement", "web": True, "words": words, "session_anchor": "plane:" + "0" * 36, "acts": 99,
                           "repository": "bromigos-org/" + "r" * 100, "issue": 2 ** 31 - 1, "google": ["g" * 40] * 8}).encode()
        self.assertGreater(len(body), broker.MAX_BODY_BYTES)
        self.assertLessEqual(len(body), self.broker.body_limit("POST", "/v1/ticket"))

    def test_a_store_that_is_away_stops_no_run(self):
        self.store.away = True
        self.assertTrue(self.begun())

    def test_kept_over_a_restart(self):
        _status, body = self.ticket()
        kept = self.broker.memory.snapshot(self.now)
        self.broker.memory = type(self.broker.memory)()
        self.broker.memory.restore(json.loads(json.dumps(kept)), self.now)
        self.assertEqual(self.redeem(body["ticket"])[0], 200)
        self.assertEqual(len(self.store.words), 1)

    def test_what_comes_from_outside_is_told_first_and_once(self):
        grant = self.begun()
        self.call("GET", "/v1/session/inbox?after=0&wait=0", grant)
        self.assertEqual(len(self.store.words), 1, "its own inbox is the store's to judge")
        self.store.away = True
        self.call("POST", "/v1/session/calls", grant, {})
        self.store.away, self.store.row = False, False
        self.call("POST", "/v1/session/calls", grant, {})
        self.store.row = True
        self.call("POST", "/v1/session/calls", grant, {})
        self.call("POST", "/v1/session/calls", grant, {})
        self.assertEqual([said for _run, said in self.store.words[1:]], [{"schema": 1, "close": "outside"}] * 3, "again until the store closed it, then no more")

    def test_a_route_nobody_judged_counts_as_outside(self):
        port = broker.SessionPort
        words = {"orders_done" if p.endswith("/orders/{id}/done") else "lab_read" if p.endswith("/lab/read") else "wheel_" + p.rsplit("/", 1)[1] if "/wheel/" in p
                 else p.removeprefix("/v1/session/").replace("/", "_") if p.startswith("/v1/session/page") else p.rsplit("/", 1)[1] for p in port.ROUTES}
        self.assertEqual(broker.INSIDE_ROUTES - words, set(), "each is a route there is")
        self.assertLessEqual({"calls", "pages", "page_get", "page_comments", "company", "act", "lab_read", "records"}, words - broker.INSIDE_ROUTES)

    def test_a_clone_of_another_private_repository_closes_them(self):
        ticket = broker.Ticket("example", 1, "7000009", "1", "w", "author", self.now + 60, ANCHOR, "example-org/app", 41, words=broker.run_words(WORDS))
        object.__setattr__(ticket, "reads", "company")
        desk = self.broker.ghost_sessions
        desk.open_words(ticket)
        said = lambda: [next(k for k in said if k != "schema") for _run, said in self.store.words]  # noqa: E731
        self.assertEqual(said(), ["open"], "that it may is no reason yet")
        for run, attempt in (("7000009", "1"), ("7000010", "1")):
            desk.grants.issue("example", run, attempt, ANCHOR, self.now + 600, self.now, repository="example-org/app", issue=41, words=True)
        grant = SimpleNamespace(business="example", run_id="7000009", run_attempt="1")
        self.assertIsNotNone(self.broker.egress.on_read, "the broker as it starts listens")
        for _ in range(2):
            self.broker.egress.on_read(grant)
        self.assertEqual(said(), ["open", "close"], "this run's alone, and once")
        self.assertEqual(self.store.words[-1][0], "7000009.1")


if __name__ == "__main__":
    unittest.main()
