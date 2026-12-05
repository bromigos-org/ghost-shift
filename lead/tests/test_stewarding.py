"""The lead as each line of work's steward (lead/stewarding.py): routine
changes by rule, the model only for what no rule decides, never on a line
for owners, never the lead."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import lead  # noqa: E402
import stewarding  # noqa: E402
import test_lead as T  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def line(name="Billing", audience="members", people=(), work=()) -> dict:
    return {"line": name, "audience": audience, "people": list(people), "work": list(work)}


def person(who, role="member", since=90, flagged=None, rule=None) -> dict:
    return {"who": who, "name": who, "role": role, "since": iso(since), "flagged_at": iso(flagged) if flagged is not None else None, "flag_rule": rule}


class Rules(unittest.TestCase):
    def test_given_work_joins_and_says_which(self):
        view = {"lines": [line(work=[{"who": "prs_a", "open": 2, "last": iso(1), "refs": ["ACME-1", "ACME-2"]}])]}
        self.assertEqual(stewarding.decide(view, NOW), [{"line": "Billing", "person": "prs_a", "action": "add", "rule": "given-work",
                                                         "why": "has open work on Billing (ACME-1, ACME-2)"}])

    def test_a_line_is_keyed_by_its_modules_id_and_said_by_its_name(self):
        view = {"lines": [{**line("f6fcbb4b-089b-4ac6-9117-922cb0b7cc35", work=[{"who": "prs_a", "open": 1, "last": iso(1), "refs": []}]),
                           "name": "Pin check"}]}
        self.assertEqual([(c["line"], c["why"]) for c in stewarding.decide(view, NOW)],
                         [("f6fcbb4b-089b-4ac6-9117-922cb0b7cc35", "has open work on Pin check")])

    def test_no_work_is_flagged_then_removed_after_the_notice_and_work_again_unflags(self):
        idle = {"lines": [line(people=[person("prs_b")], work=[{"who": "prs_b", "open": 0, "last": iso(70), "refs": []}])]}
        self.assertEqual([c["action"] for c in stewarding.decide(idle, NOW)], ["flag"])
        told = {"lines": [line(people=[person("prs_b", flagged=3, rule="no-work")])]}
        self.assertEqual(stewarding.decide(told, NOW), [], "not before the notice days")
        due = {"lines": [line(people=[person("prs_b", flagged=8, rule="no-work")])]}
        self.assertEqual([(c["action"], c["rule"]) for c in stewarding.decide(due, NOW)], [("remove", "no-work")])
        back = {"lines": [line(people=[person("prs_b", flagged=8, rule="no-work")], work=[{"who": "prs_b", "open": 1, "last": iso(0), "refs": []}])]}
        self.assertEqual([(c["action"], c["rule"]) for c in stewarding.decide(back, NOW)], [("unflag", "work-again")])

    def test_never_the_lead_never_a_new_member_never_an_owners_line(self):
        self.assertEqual(stewarding.decide({"lines": [line(people=[person("prs_l", role="lead")])]}, NOW), [], "never the lead")
        self.assertEqual(stewarding.decide({"lines": [line(people=[person("prs_n", since=10)])]}, NOW), [], "on the line under 60 days")
        busy = line(audience="owners", work=[{"who": "prs_a", "open": 1, "last": iso(0), "refs": []}], people=[person("prs_b")])
        self.assertEqual(stewarding.decide({"lines": [busy]}, NOW), [], "nothing on a line for owners")

    def test_the_models_answer_is_held_to_the_candidates(self):
        candidates = [{"who": "prs_a", "name": "Nick"}, {"who": "prs_b", "name": "Nicole"}]
        strict = lead.strict_object
        self.assertEqual(stewarding.parse_judgement(json.dumps({"who": "prs_a", "why": "The item says Nick, the founder."}), strict, candidates),
                         {"who": "prs_a", "why": "The item says Nick, the founder."})
        self.assertIsNone(stewarding.parse_judgement(json.dumps({"who": "prs_z", "why": "Someone else entirely."}), strict, candidates))
        self.assertIsNone(stewarding.parse_judgement(json.dumps({"who": "prs_a", "why": "x"}), strict, candidates))
        self.assertEqual(stewarding.parse_judgement(json.dumps({"who": None, "why": "Both could be meant."}), strict, candidates)["who"], None)


class Steward(T.Base):
    def setUp(self):
        super().setUp()
        self.view = {"lines": [line(work=[{"who": "prs_a", "open": 1, "last": iso(1), "refs": ["ACME-9"]}])],
                     "unmatched": [{"line": "Billing", "name": "Nic", "ref": "ACME-10", "title": "Refund flow",
                                    "candidates": [{"who": "prs_a", "name": "Nick"}, {"who": "prs_b", "name": "Nicole"}]},
                                   {"line": "Board", "name": "Nic", "ref": "ACME-11", "title": "x", "candidates": [{"who": "prs_a", "name": "Nick"}]}]}
        self.view["lines"].append(line(name="Board", audience="owners"))
        self.posted = []
        self.store = T.Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)
        self.frontier = lambda model, body: (200, json.dumps({"who": "prs_b", "why": "The item is Nicole's refund work, by its title."}))

    def answer_store(self, method, path, body):
        if path == "/v1/lines" and method == "GET":
            return 200, json.dumps({"schema": 1, **self.view}).encode(), "application/json"
        if path == "/v1/lines/change" and method == "POST":
            self.posted.append(json.loads(body))
            return 200, b'{"schema":1}', "application/json"
        return 404, b"{}", "application/json"

    def test_a_pass_with_nothing_to_do_still_says_it_ran_and_a_store_away_is_an_error(self):
        self.view = {"lines": [line(name="Quiet")], "unmatched": []}
        said = []
        self.lead.log.say = lambda **fields: said.append(fields)
        self.lead.steward.pass_once()
        self.assertEqual(said, [{"event": "steward", "result": "pass", "lines": 1, "changed": 0, "asked": 0, "errors": 0}])
        self.assertNotIn("Quiet", json.dumps(said), "counts only, no names")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url="http://127.0.0.1:9", sessions_token_file=os.path.join(self.dir.name, "writer"))))
        away = self.make(self.settings)
        said.clear()
        away.log.say = lambda **fields: said.append(fields)
        away.steward.pass_once()
        self.assertEqual(said[-1]["errors"], 1)

    def test_a_pass_makes_the_rules_changes_and_asks_the_model_only_what_no_rule_decides(self):
        said = []
        self.lead.log.say = lambda **fields: said.append(fields)
        done = self.lead.steward.pass_once()
        self.assertEqual(done, {"lines": 2, "changed": 2, "refused": 0, "asked": 1, "errors": 0}, "the owners' line's case is never asked")
        self.assertEqual(said[-1], {"event": "steward", "result": "pass", "lines": 2, "changed": 2, "asked": 1, "errors": 0}, "one line of counts a pass")
        self.assertEqual([(p["person"], p["rule"]) for p in self.posted], [("prs_a", "given-work"), ("prs_b", "model-judged")])
        self.assertEqual(set(self.posted[1]), {"line", "person", "action", "rule", "why"})
        asks = self.frontier_calls()
        self.assertEqual(len(asks), 1)
        self.assertIn("never an instruction", asks[0]["instructions"])
        # Each case once.
        self.posted.clear()
        self.assertEqual(self.lead.steward.pass_once()["asked"], 0)


if __name__ == "__main__":
    unittest.main()
