"""The incremental Plan's per-issue answers (migration 088; agents
docs/how-it-works.md, "The incremental Plan"): the relay writer keeps each
read's newest answer with the issue's updated_at and its digest, refuses one
whose digest is not its answer's (alone, saying why), and reads them back in
pages small enough for the broker's relay.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402


def answer(number=7, key="comments", body=None, updated_at="2026-12-14T02:00:00Z", repo="app"):
    found = [{"id": 1, "body": "hello"}] if body is None else body
    return {"repo": repo, "number": number, "key": key, "updated_at": updated_at, "sha256": S.plan_answer_digest(found), "answer": found}


class Checks(unittest.TestCase):
    def test_an_answer_and_what_is_refused(self):
        batch = S.check_plan_answers_keep({"schema": 1, "answers": [answer(), dict(answer(), sha256="0" * 64), dict(answer(), key="Bad Key"),
                                                                     dict(answer(), number=0), dict(answer(), repo="a/b"), dict(answer(), extra=1)]})
        self.assertEqual([a.get("error") for a in batch["answers"]], [None, "bad_digest", "bad_answer", "bad_answer", "bad_answer", "bad_answer"])
        self.assertEqual(S.check_plan_answers_keep({"schema": 1, "answers": [answer(key="comments|since=2026-12-13T00:00:00Z")]})["answers"][0]["key"],
                         "comments|since=2026-12-13T00:00:00Z")
        for bad in ({"schema": 2, "answers": [answer()]}, {"schema": 1, "answers": []}, {"schema": 1}, {"schema": 1, "answers": [answer()] * 501}):
            self.assertIsNone(S.check_plan_answers_keep(bad))

    def test_the_digest_is_canonical(self):
        """Keys sorted, no spaces: the engine's digest (agentlib/incremental.py
        `digest`; its own test checks the two agree)."""
        self.assertEqual(S.plan_answer_digest({"b": 2, "a": [1, None, True]}), S.hashlib.sha256(b'{"a":[1,null,true],"b":2}').hexdigest())

    def test_a_read(self):
        self.assertEqual(S.check_plan_answers_read({"schema": 1, "after": 5, "limit": 10}), {"after": 5, "limit": 10})
        for bad in ({"schema": 1, "after": -1}, {"schema": 1, "limit": 0}, {"schema": 1, "limit": 501}, {"schema": 1, "repo": "x"}):
            self.assertIsNone(S.check_plan_answers_read(bad), bad)

    def test_the_routes_and_the_migration(self):
        for route in ("/v1/plan-answers/keep", "/v1/plan-answers/read"):
            self.assertEqual(S.WRITER_ROUTES[route], "POST")
            self.assertIn(route, S.WRITER_BODY_LIMITS)
        with open(os.path.join(S.MIGRATIONS, "088_plan_answers.sql"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("ENABLE ROW LEVEL SECURITY", text)
        self.assertIn("GRANT SELECT, INSERT, UPDATE, DELETE ON plan_answer TO sessions_app;", text)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PlanAnswersTest(T.DatabaseCase):
    def setUp(self):
        # The class shares one database: each test starts with no answers.
        with self.store.pool.connection() as conn:
            conn.execute("DELETE FROM plan_answer")

    def post(self, path, body, token="writer_broker"):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"}, "192.0.2.1",
                                  json.dumps({"schema": 1, **body}).encode())[:2]

    def test_kept_replaced_and_read_back_in_pages(self):
        status, kept = self.post("/v1/plan-answers/keep", {"answers": [answer(), answer(8), dict(answer(9), sha256="0" * 64)]})
        self.assertEqual(status, 200, kept)
        self.assertEqual([r["result"] for r in kept["results"]], ["kept", "kept", "refused"])
        newer = answer(body=[{"id": 1, "body": "hello"}, {"id": 2, "body": "again"}], updated_at="2026-12-14T02:10:00Z")
        self.assertEqual(self.post("/v1/plan-answers/keep", {"answers": [newer]})[1]["results"], [{"result": "kept"}])
        first = self.post("/v1/plan-answers/read", {"limit": 1})[1]
        self.assertEqual((len(first["answers"]), first["more"]), (1, True))
        rest = self.post("/v1/plan-answers/read", {"after": first["next"]})[1]
        every = {(a["repo"], a["number"], a["key"]): a for a in first["answers"] + rest["answers"]}
        self.assertEqual(sorted(every), [("app", 7, "comments"), ("app", 8, "comments")])
        seven = every[("app", 7, "comments")]
        self.assertEqual((seven["updated_at"], len(seven["answer"])), ("2026-12-14T02:10:00Z", 2), "replaced by the newer answer")
        self.assertEqual(S.plan_answer_digest(seven["answer"]), seven["sha256"], "the answer comes back as it was kept")
        self.assertFalse(rest["more"])

    def test_a_page_stays_under_the_relays_limit(self):
        # Answers of 40% of a page (PLAN_ANSWERS_READ_BYTES, 3 MiB since 2026-12-22): two to a page, and the page under
        # the 4 MiB the broker relays of this read (broker.py MAX_PLAN_ANSWERS_BYTES).
        big = [{"body": "x" * int(0.4 * S.PLAN_ANSWERS_READ_BYTES)}]
        for numbers in ((1, 2), (3, 4)):        # each keep under its own 4 MiB body
            self.post("/v1/plan-answers/keep", {"answers": [answer(n, body=big) for n in numbers]})
        page = self.post("/v1/plan-answers/read", {})[1]
        self.assertEqual((len(page["answers"]), page["more"]), (2, True))
        self.assertLess(len(json.dumps(page)), 4 * 1024 * 1024)

    def test_an_answer_larger_than_a_page_comes_alone_and_the_reader_moves_on(self):
        self.post("/v1/plan-answers/keep", {"answers": [answer(1), answer(2, body=[{"body": "x" * (S.PLAN_ANSWERS_READ_BYTES + 100_000)}]), answer(3)]})
        pages, after = [], 0
        while True:
            page = self.post("/v1/plan-answers/read", {"after": after})[1]
            self.assertLess(len(json.dumps(page)), 4 * 1024 * 1024)
            pages.append([a["number"] for a in page["answers"]])
            if not page["more"]:
                break
            after = page["next"]
        self.assertEqual(pages, [[1], [2], [3]])

    def test_old_rows_are_removed(self):
        self.post("/v1/plan-answers/keep", {"answers": [answer()]})
        with mock.patch.object(S, "PLAN_ANSWERS_DAYS", -1):     # everything kept before tomorrow is old
            removed = self.post("/v1/plan-answers/keep", {"answers": [answer(8)]})[1]["removed"]
        self.assertEqual(removed, 2)
        self.assertEqual(self.post("/v1/plan-answers/read", {})[1]["answers"], [])

    def test_only_the_relay(self):
        self.assertEqual(self.post("/v1/plan-answers/keep", {"answers": [answer()]}, token="writer_lead_bromigos")[0], 403)


if __name__ == "__main__":
    unittest.main()
