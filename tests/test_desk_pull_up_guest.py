"""A guest joining during the desk's last fallback page search, with nothing
found, gets the same answer as any guest joining mid-search: nothing is pulled
up while someone outside the company is on the call, and no page is named
. Uses the store stand-in of tests/test_desk_pull_up.py, which
refuses what the broker's page routes refuse."""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_desk_pull_up as pull_up  # noqa: E402
from test_desk_pull_up import Store, deskd  # noqa: E402


class GuestDuringTheLastFallback(unittest.TestCase):
    setUpClass = pull_up.PullUp.__dict__["setUpClass"]
    tearDownClass = pull_up.PullUp.__dict__["tearDownClass"]
    setUp = pull_up.PullUp.setUp
    ask = pull_up.PullUp.ask

    def join_on_search(self, number: int):
        """A guest joins while the store answers the `number`-th page search (from 1)."""
        searches = []

        def during():
            searches.append(1)
            if len(searches) == number:
                self.board.set_in_call({"Nick": True, "A guest": False}, True)
            else:
                Store.during["/v1/session/pages"] = during
        Store.during["/v1/session/pages"] = during

    def test_a_guest_joining_during_the_final_fallback_with_no_hits_gets_sharing_blocked(self):
        self.board.set_in_call({"Nick": True}, True)
        # "zebra quokka": the whole words, then each word alone; none finds a page.
        self.join_on_search(3)
        answer, shown = self.ask(q="zebra quokka")
        searched = [d["q"] for p, d in Store.seen if p == "/v1/session/pages"]
        self.assertEqual(searched, ["zebra quokka", "quokka", "zebra"], "the guest joined during the last fallback")
        self.assertFalse(answer["ok"])
        self.assertIn("A guest", answer["error"])
        self.assertIn("nothing is pulled up on the shared screen now", answer["error"])
        self.assertNotIn("no page", answer["error"])
        self.assertEqual(shown, [])
        self.assertEqual([p for p, _ in Store.seen if p != "/v1/session/pages"], [], "nothing opened")
        self.assertNotIn("others", answer)
        self.assertNotIn("pg_", json.dumps(answer), "no page to read aloud")

    def test_no_hits_with_only_the_company_on_the_call_still_says_no_page(self):
        self.board.set_in_call({"Nick": True}, True)
        answer, shown = self.ask(q="zebra quokka")
        self.assertFalse(answer["ok"])
        self.assertIn("no page of the company found", answer["error"])
        self.assertEqual(shown, [])


if __name__ == "__main__":
    unittest.main()
