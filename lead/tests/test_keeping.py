"""The lead's card keeper (lead/keeping.py; docs/lead.md, "Keeping the cards
true"): the owner's cards from the feed's `for_keeper`, two readings each,
a `keep` request only when both agree (the same pull request for `done`),
in the shape the broker and the tick take; nothing when they disagree. The
stand-in gateway and broker are the lead's tests' own (test_lead.py)."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import keeping  # noqa: E402

KEY = "keep/app#12/20270115T06"


def card(**changes) -> dict:
    base = {"key": KEY, "card": "app#12", "source": "github", "lane": "proposed", "title": "Choose the error page's wording", "text": "The upload page needs words.",
            "kind": "", "labels": ["agent-filed"], "created_at": "2027-01-10T08:00:00Z", "updated_at": "2027-01-12T08:00:00Z", "untouched": False,
            "may_take": True, "last": None,
            "evidence": [{"ref": "site#40", "title": "Error page wording for empty uploads", "merged_at": "2027-01-14T08:00:00Z", "body": "Adds the words."}]}
    base.update(changes)
    return base


def reading(verdict="done", line="The error page wording shipped in site#40.", evidence="site#40", lane=""):
    return json.dumps({"verdict": verdict, "line": line, "evidence": evidence, "lane": lane})


class Keep(T.Base):
    def setUp(self):
        self.for_keeper = [card()]
        super().setUp()
        self.local = lambda body: (200, reading())
        self.frontier = lambda model, body: (200, reading(line="Settled by site#40, which adds the wording."))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_keeper": self.for_keeper}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_both_agree_and_the_request_has_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.keeping.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["evidence"], sent["lane"], sent["repo"], sent["paths"]),
                         ("keep", "keep", KEY, "done", "site#40", "", "", []))
        self.assertEqual(sent["body"], "Settled by site#40, which adds the wording.", "the frontier's words")
        import broker as broker_mod
        from agentlib import policy
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], "done", "and the tick")
        self.assertEqual(self.lead.keeping.pass_once(), 0, "read once a window")
        self.assertEqual(self.make().keeping.waiting(), [], "a restart remembers it from the log")

    def test_disagreeing_readings_change_nothing(self):
        self.local = lambda body: (200, reading("owner", "Open the Plane app and choose a wording; the upload page waits on it.", ""))
        self.assertEqual(self.lead.keeping.pass_once(), 1)
        self.assertEqual(self.taken, [])
        self.assertEqual(self.lead.keeping.waiting(), [], "and it is not read again in this window")

    def test_done_needs_the_same_pull_request_from_the_cards_own_evidence(self):
        self.assertIsNone(keeping.combine(keeping.parse_reading(reading(), T.lead.strict_object, T.lead.text_ok, card()),
                                          keeping.parse_reading(reading(evidence="site#41"), T.lead.strict_object, T.lead.text_ok,
                                                                card(evidence=[{"ref": "site#41"}]))))
        self.assertIsNone(keeping.parse_reading(reading(evidence="site#99"), T.lead.strict_object, T.lead.text_ok, card()), "not offered")

    def test_agent_only_when_the_card_may_be_taken(self):
        def parse(text, **over):
            return keeping.parse_reading(text, T.lead.strict_object, T.lead.text_ok, card(**over))
        self.assertIsNone(parse(reading("agent", "An engineer can choose the words.", "", "coordinator"), may_take=False))
        self.assertEqual(parse(reading("agent", "An engineer can choose the words.", "", "lead"), lane="needs_you")["lane"], "coordinator",
                         "the lead takes proposals only")
        both = keeping.combine(parse(reading("agent", "An engineer can.", "", "lead")), parse(reading("agent", "The coordinator can.", "", "coordinator")))
        self.assertEqual(both["lane"], "coordinator")

    def test_answers_are_read_strictly(self):
        for bad in ('{"verdict": "done"}', reading("maybe"), reading("owner", "short", ""), reading("owner", "Open the app and pick; it waits.", "site#40"),
                    reading("not_yet", "Waits for the sign-in page.", "", "lead"), "not json"):
            self.assertIsNone(keeping.parse_reading(bad, T.lead.strict_object, T.lead.text_ok, card()), bad)


if __name__ == "__main__":
    unittest.main()
