"""POST /v1/shell-places (docs/how-it-works.md, "Which shell set"): the
tick's job alone, two whole numbers for each shell set of its own business,
and nothing else of the lab."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
from test_broker import Case, claims, sign, tick_claims  # noqa: E402
from test_observe import observe_claims, setUpModule, vector  # noqa: E402,F401

QUERY = "the places of every shell set"


def place(business, pool, what, value, **more):
    return {"business": business, "pool": pool, "what": what, **more}, value


class Places(Case):
    def setUp(self):
        super().setUp()
        self.series, self.calls, self.down = [], [], False
        self.configure({"node_cpu": "never asked here", "shell_places": QUERY})

    def configure(self, queries, businesses=("example",)):
        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": list(businesses),
                                                         "queries": queries}), {"example", "other"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=self.get, clock=lambda: self.mono)

    def get(self, url, timeout):
        self.calls.append(url)
        if self.down:
            raise OSError("timed out")
        return vector(*self.series)

    def ask(self, token=None, body=b'{"schema": 1}', method="POST"):
        token = sign(self.tick()) if token is None else token
        return self.broker.handle(method, "/v1/shell-places", {"authorization": f"Bearer {token}"} if token else {}, "192.0.2.50", body)

    def tick(self, **changes):
        return tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, **changes)

    def last(self):
        return [line for line in self.lines if line.get("event") == "shell_places"][-1]

    def test_the_tick_gets_its_own_sets_two_numbers_and_nothing_else(self):
        self.series = [place("example", "example-shell", "max", 7, node="ci-node"), place("example", "example-shell", "used", 2),
                       place("example", "example-shell-arm", "max", 0), place("example", "example-shell-arm", "used", 0),
                       place("other", "other-shell", "max", 4), place("other", "other-shell", "used", 1),
                       place("example", "half", "max", 3), place("example", "odd", "max", 1.5), place("example", "odd", "used", 0),
                       place("example", "minus", "max", -1), place("example", "minus", "used", 0),
                       place("example", "bad name", "max", 1), place("example", "bad name", "used", 0),
                       place("example", "example-shell", "nodes", 9), ({"nodename": "ci-node"}, 3)]
        status, answer = self.ask()
        self.assertEqual(status, 200)
        self.assertEqual(set(answer), {"schema", "taken_at", "sets"})
        self.assertEqual(answer["sets"], {"example-shell": {"max": 7, "used": 2}, "example-shell-arm": {"max": 0, "used": 0}})
        self.assertEqual(self.calls, [f"http://prometheus.monitoring:9090/api/v1/query?query={broker.urllib.parse.quote(QUERY, safe='')}"], "that one query alone")
        self.assertEqual((self.last()["decision"], self.last()["business"], self.last()["sets"]), ("answered", "example", 2))
        self.assertNotIn("example-shell", json.dumps(self.last()), "the log has the count")

    def test_no_other_job_and_no_token_twice(self):
        self.assertEqual(self.ask(token="")[0], 403)
        self.assertEqual(self.ask(token=sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403, "the doctor's observe job has its own route")
        self.assertEqual(self.ask(token=sign(claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403, "a work run's ticket job")
        for changes in ({"runner_environment": "github-hosted"}, {"ref": "refs/heads/other"}, {"repository_id": "1"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.ask(token=sign(self.tick(**changes)))[0], 403)
        self.assertEqual(self.calls, [])
        token = sign(self.tick())
        self.assertEqual((self.ask(token=token)[0], self.ask(token=token)[0]), (200, 403))

    def test_the_caller_chooses_nothing(self):
        for body in (b"", b"{}", b"[]", b'{"schema": 2}', b'{"schema": 1, "business": "other"}', b'{"schema": 1, "query": "up"}', b"not json"):
            with self.subTest(body=body):
                self.assertEqual(self.ask(body=body)[0], 400)
        self.assertEqual(self.ask(body=b'{"schema": 1, "x": "' + b"a" * 300 + b'"}')[0], 413)
        self.assertEqual(self.ask(method="GET")[0], 405)
        self.assertEqual(self.calls, [])

    def test_a_lab_that_does_not_answer_and_a_second_ask_too_soon(self):
        self.down = True
        self.assertEqual(self.ask()[0], 503)
        self.down = False
        self.assertEqual(self.ask()[0], 429)

    def test_without_the_query_or_the_business_there_is_no_answer(self):
        self.configure({"node_cpu": "up"})
        self.assertEqual(self.ask()[0], 404)
        self.broker.observe_desk = broker.ObserveDesk()
        self.assertEqual(self.ask()[0], 404)
        self.configure({"shell_places": QUERY}, businesses=("other",))
        self.assertEqual(self.ask()[0], 403)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
