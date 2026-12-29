"""The lead loads the company's rules (company-rules.yml, from the feed's
`rules`; docs/company-rules.md) into its frontier calls that write, plan,
answer, decide, unstick or triage work, and only the rules for it.

Run from the repository root:
    python3 -m unittest discover -s lead/tests -p test_company_rules_lead.py
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import lead  # noqa: E402
from test_lead import Base  # noqa: E402
from agentlib import companyrules, miniyaml  # noqa: E402


def rules() -> list:
    """This checkout's company rules, or, in a business that keeps none, two of this test's own."""
    path = os.path.join(ROOT, companyrules.FILE)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            data = miniyaml.loads(handle.read())
    else:
        one = {"kind": "rule", "area": "security", "rule": "Never use the owner's sign-in for a test.", "why": "His login was used.",
               "date": "2026-11-30", "source": "the owner"}
        data = {"schema": 1, "rules": {"CR-1": dict(one, **{"for": ["lead", "vector"]}), "CR-2": dict(one, **{"for": ["vector"]})}}
    entries, errors = companyrules.check(data)
    assert not errors, errors
    return entries


class LoadsTheRules(Base):
    def setUp(self):
        self.rules = rules()
        super().setUp()

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "rules": self.rules}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def test_the_brief_carries_every_rule_for_the_lead_and_no_other(self):
        self.process()
        brief_call = [c for c in self.frontier_calls() if "write the brief" in c["instructions"]][-1]
        mine = companyrules.for_audience(self.rules, "lead")
        self.assertTrue(mine)
        for entry in mine:
            self.assertIn(f"- {entry['id']} (", brief_call["instructions"], f"{entry['id']}: {entry['rule'][:60]}")
        for entry in self.rules:
            if "lead" not in entry["for"]:
                self.assertNotIn(f"- {entry['id']} (", brief_call["instructions"])
        reading_call = [c for c in self.frontier_calls() if "write the brief" not in c["instructions"]][0]
        self.assertNotIn("## The company's rules", reading_call["instructions"], "reading the owner's words needs none")

    def test_each_deciding_call_is_ruled(self):
        """Every call site that writes, plans, answers, decides, unsticks or
        triages work asks the frontier with Lead.ruled: a site that stops
        doing so fails here."""
        wanted = {"lead.py": 3, "sizing.py": 1, "answering.py": 2, "unsticking.py": 2, "triaging.py": 2, "asking.py": 1}
        for name, count in wanted.items():
            with open(os.path.join(ROOT, "lead", name), encoding="utf-8") as handle:
                text = handle.read()
            self.assertEqual(text.count(".respond(self.ruled(") + text.count(".respond(self.lead.ruled("), count, name)

    def test_read_once_in_a_while_and_kept_when_the_feed_is_away(self):
        text = self.lead.company_rules()
        self.assertIn("## The company's rules", text)
        feeds = len([s for s in self.broker.seen if s["path"] == "/v1/lead/feed"])
        self.assertEqual(self.lead.company_rules(), text)
        self.assertEqual(len([s for s in self.broker.seen if s["path"] == "/v1/lead/feed"]), feeds, "read again only after RULES_SECONDS")
        self.lead.clock = lambda: 1800000000.0 + lead.RULES_SECONDS + 1
        self.repos = None
        self.rules = []
        self.assertEqual(self.lead.company_rules(), "", "a feed with no rules: none")

    def test_no_rules_in_the_feed_changes_nothing(self):
        self.rules = []
        self.assertEqual(self.lead.ruled("PROMPT"), "PROMPT")


if __name__ == "__main__":
    unittest.main()
