"""The broker's side of the lead's newer request kinds (broker.py
`parse_lead_request`): a big ticket's plan (`plan`). Each is
checked by its shape only; the tick decides. Business-neutral fixtures."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402

KEY = "plan/app/12/20261127T195000Z"
PLAN = {"plan": "1. Read the parser and its tests.\n2. Read files in large blocks.", "done_when": "The timing test reads a million lines in two seconds.",
        "review": {"model": "gpt-6.2-astra", "verdict": "agree", "reason": "The steps are in order."}}


def request(kind="plan", **changes) -> dict:
    base = {"request_id": "d" * 32, "business": "example", "kind": kind, "repo": "app", "title": "Plan: rework the parser",
            "body": json.dumps(PLAN), "paths": [], "size": 1,
            "source": {"intake_id": "f" * 32, "provenance": "lead_plan", "quote": "Plan: rework the parser"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:30:00Z", "target": "plan", "key": KEY, "decision": "plan"}
    base.update(changes)
    return base


def parsed(data: dict, business: str = "example"):
    return broker.parse_lead_request(json.dumps(data).encode(), business)


class Plan(unittest.TestCase):
    def test_a_plan_of_the_repository_it_names(self):
        self.assertIsNotNone(parsed(request()))
        self.assertIsNotNone(parsed(request(decision="unknown", body="No plan could be written for this ticket: no answer.")))
        for bad in ({"repo": "other"}, {"decision": "big"}, {"key": "size/app/12/20261127T195000Z"}, {"paths": ["src/x.py"]}, {"size": 3},
                    {"target": "size"}, {"source": {"intake_id": "f" * 32, "provenance": "lead_size", "quote": "q"}}, {"agreement": "split"}):
            self.assertIsNone(parsed(request(**bad)), bad)
        self.assertIsNone(parsed(request(), business="other"), "another business's token")

    def test_the_size_check_may_say_big(self):
        size = request(kind="size", target="size", key="size/app/12/20261127T195000Z", decision="big",
                       source={"intake_id": "f" * 32, "provenance": "lead_size", "quote": "Size check: rework the parser"},
                       body=json.dumps({"verdict": "big", "reason": "One outcome, but wide.", "duplicate_of": 0, "children": [], "count": 0}))
        self.assertIsNotNone(parsed(size))


if __name__ == "__main__":
    unittest.main()
