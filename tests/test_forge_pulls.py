"""What Act asks about a pull request on the lab forge (scripts/agentlib/forgepulls.py):
each ask as the broker's own reader takes it, asked again while nobody answers,
and never taken for a landing."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "broker")]

import forgetokens  # noqa: E402
from agentlib import brokerclient, forgepulls, homes  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

SHA = "a" * 40


class Broker:
    def __init__(self, *answers):
        self.answers, self.asks, self.minted = list(answers), [], 0

    def token(self, audience):
        self.minted += 1
        return f"a.b.{self.minted}"

    def answer(self, request, max_bytes, timeout):
        self.asks.append((request.full_url, request.headers["Authorization"], request.data))
        found = self.answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found


def client(broker):
    return forgepulls.ForgePulls("http://broker:8080", broker.token, "acme", answer=broker.answer, sleep=lambda _s: None)


class Pulls(unittest.TestCase):
    def test_each_ask_is_one_the_broker_takes(self):
        broker = Broker((200, {"number": 100012, "created": True, "state": "open"}), (200, {"closed": True, "already": False, "branch_deleted": True}), (200, {"state": "asked"}), (200, {"deleted": True}))
        gh = client(broker)
        self.assertEqual(gh.open_pull("acme", "app", "agent/issue-9", "main", "Nine", "Text\n", "run-1", draft=True)["number"], 100012)
        self.assertTrue(gh.close_pull("acme", "app", 100012, "Not needed.", delete_branch=True)["branch_deleted"])
        self.assertEqual(gh.land("Acme", "app", 100012, SHA, "Approved. " * 400), "asked")
        self.assertTrue(gh.drop_branch("acme", "app", "agent/issue-9"))
        for (url, auth, body), number, action in zip(broker.asks, range(1, 5), ("open", "close", "land", "drop")):
            self.assertEqual((url, auth), ("http://broker:8080" + forgetokens.PR_ROUTE, f"Bearer a.b.{number}"))
            self.assertIsNotNone(forgetokens.read_pr(body), body[:200])
            self.assertEqual(json.loads(body)["action"], action)

    def test_no_answer_is_asked_again_and_a_refusal_is_not(self):
        broker = Broker(OSError("away"), (503, {}), (200, {"state": "asked_already"}))
        self.assertIn(client(broker).land("acme", "app", 100012, SHA, "x"), forgepulls.ASKED)
        self.assertEqual((len(broker.asks), broker.minted), (3, 3), "each with a token of its own")
        broker = Broker((409, {"error": "refused", "reason": "not_official"}))
        with self.assertRaises(GitHubError) as caught:
            client(broker).land("acme", "app", 100012, SHA, "x")
        self.assertIn("not_official", str(caught.exception))
        self.assertEqual(len(broker.asks), 1)

    def test_a_restart_and_the_two_refusals_that_stand(self):
        broker = Broker((200, {"state": "started"}), (409, {"error": "refused", "reason": "closed_by_another"}), (409, {"error": "refused", "reason": "timeline_full"}), (409, {"error": "refused", "reason": "asked_of_lane"}))
        gh, out = client(broker), io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual([gh.again("acme", "app", 100012, SHA, "Started again.") for _ in range(3)], ["started", "closed_by_another", "timeline_full"])
            self.assertRaises(GitHubError, gh.again, "acme", "app", 100012, SHA, "x")
        self.assertIsNotNone(forgetokens.read_pr(broker.asks[0][2]))
        self.assertEqual([line.split(": ")[0] for line in out.getvalue().splitlines()], ["::warning::app#100012"] * 2)

    def test_what_says_nothing_is_no_yes(self):
        for call in (lambda gh: gh.land("acme", "app", 1, SHA, "x"), lambda gh: gh.close_pull("acme", "app", 1, "x"), lambda gh: gh.again("acme", "app", 1, SHA, "x"), lambda gh: gh.open_pull("acme", "app", "agent/issue-9", "main", "t", "", "k")):
            with self.assertRaises(GitHubError):
                call(client(Broker((200, {}))))
        self.assertNotIn(client(Broker((200, {"state": "moved"}))).land("acme", "app", 1, SHA, "x"), forgepulls.ASKED)
        with self.assertRaises(GitHubError):
            client(Broker()).land("other", "app", 1, SHA, "x")

    def test_a_job_with_no_identity_asks_nothing(self):
        def none(_audience):
            raise brokerclient.NoToken("no identity here")
        broker = Broker()
        with self.assertRaises(GitHubError):
            forgepulls.ForgePulls("http://broker:8080", none, "acme", answer=broker.answer).land("acme", "app", 1, SHA, "x")
        self.assertEqual(broker.asks, [])


class ByHome(unittest.TestCase):
    def test_only_for_a_repository_there_and_only_in_act(self):
        from test_homes import registry
        said = []

        class There:
            def close_pull(self, *args):
                said.append(args)
        asks = Broker((200, {"state": "asked"}))
        gh = homes.ByHome(There(), None, registry(app="forge", web="github"), "acme", pulls=client(asks))
        self.assertEqual(gh.land("acme", "app", 100012, SHA, "x"), "asked")
        gh.close_pull("acme", "web", 12, comment="why")
        self.assertEqual(said, [("acme", "web", 12)])
        for asked in (lambda: gh.land("acme", "web", 12, SHA, "x"), lambda: homes.ByHome(There(), None, registry(app="forge"), "acme").land("acme", "app", 1, SHA, "x")):
            with self.assertRaises(GitHubError):
                asked()
        self.assertEqual(len(asks.asks), 1)


if __name__ == "__main__":
    unittest.main()
