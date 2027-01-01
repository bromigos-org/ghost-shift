"""The store held to what bromigOS's clients send it (client_contract.json).

bromigOS's coordinator MCP server (`bromigos mcp`, lib/bromigos_mcp.py)
reads /v1/stats, /v1/command and /v1/tracker on the people's port. Its tests
hold every read it makes to tests/ghosts/store_contract.json in the bromigOS
repository, through a stand-in store that refuses the rest; this file is the
store's copy of that contract, and these tests hold the store to it. A change
to what the store accepts here changes both files, or the client sends what
the store refuses with a bare 400 (2026-12-10: `flow` and `usage` sent days
the store takes only as a whole number from 7 to 90).

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN). The companies are made up."""

from __future__ import annotations

import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import stats as X  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_stats import StatsCase  # noqa: E402

with open(os.path.join(HERE, "client_contract.json")) as f:
    CONTRACT = json.load(f)
ROUTES = CONTRACT["routes"]


class ContractShapeTest(unittest.TestCase):
    """What can be read off the store's code without a database."""

    def test_the_params_are_the_stores(self):
        for path, route in ROUTES.items():
            name = path.removeprefix("/v1/")
            self.assertIn([name], S.OVERVIEW_ROUTES, path)
            self.assertEqual(S.OVERVIEW_QUERY[name], set(route["params"]), f"{path}: change client_contract.json and bromigOS's copy")

    def test_the_stats_days_and_buckets_are_the_stores(self):
        self.assertEqual(ROUTES["/v1/stats"]["numbers"]["days"], [X.MIN_DAYS, X.MAX_DAYS])
        self.assertEqual(ROUTES["/v1/stats"]["choices"]["bucket"], list(X.BUCKETS))

    def test_numbers_and_company_names_read_as_the_store_reads_them(self):
        low, high = ROUTES["/v1/stats"]["numbers"]["days"]
        for value in ("0", "7", "90", "07", "7.0", "-7", "x", "1" * 20):
            fits = bool(re.fullmatch(CONTRACT["number_pattern"], value))
            self.assertEqual(S._number(value, 0, 10 ** 19, 0) is not None, fits, value)
        self.assertIsNone(S._number(str(low - 1), low, high, 28))
        for name in ("bromigos", "northwind", "example-co", "a", "a" * 41, "a" * 42, "-a", "A", "a_b", ""):
            self.assertEqual(bool(S._NAME_RE.fullmatch(name)), bool(re.fullmatch(CONTRACT["companies"]["pattern"], name)), name)


def _queries(route):
    """Each query the contract says the store takes, and each it says it refuses."""
    takes, refuses = [""], []
    for name, (low, high) in route["numbers"].items():
        takes += [f"{name}={low}", f"{name}={high}"]
        refuses += [f"{name}={low - 1}", f"{name}={high + 1}", f"{name}={low}.0", f"{name}=0{low}"]
    for name, allowed in route["choices"].items():
        takes += [f"{name}={v}" for v in allowed]
        refuses.append(f"{name}=not-a-choice")
    takes.append("companies=example-co,night-block")
    refuses += ["companies=" + ",".join(["example-co"] * (CONTRACT["companies"]["most"] + 1)), "companies=Example_Co", "unknown=1"]
    return takes, refuses


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ContractTest(StatsCase):
    def test_the_store_takes_what_the_contract_says_and_refuses_the_rest(self):
        for path, route in ROUTES.items():
            takes, refuses = _queries(route)
            for query in takes:
                status, answer = self.get(f"{path}?{query}" if query else path)
                self.assertEqual(status, 200, (path, query, answer))
            for query in refuses:
                self.assertEqual(self.get(f"{path}?{query}")[0], 400, (path, query))

    def test_the_coordinators_reads_as_it_sends_them(self):
        # lib/bromigos_mcp.py: flow, usage, tickets and search, each read as urlencode() writes it.
        for path in ("/v1/stats?companies=example-co%2Cnight-block&days=7&bucket=day", "/v1/stats?companies=example-co&days=90&bucket=day",
                     "/v1/command?companies=example-co%2Cnight-block&days=7", "/v1/tracker?companies=example-co&open=true",
                     "/v1/tracker?companies=example-co&assignee=ghost%3Abuilder&open=false"):
            status, answer = self.get(path)
            self.assertEqual(status, 200, (path, answer))


if __name__ == "__main__":
    unittest.main()
