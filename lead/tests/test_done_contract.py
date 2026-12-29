"""The done contract before planning, and the milestone gate (lead/sizing.py;
ticket 1558, ticket 1701, control#4118).

With the lead's `done_contract` setting on, a big ticket's plan is handed on
only with a done contract: each criterion with its check and its pass
observable, in ordered milestones. The plan reviewer reads that same
contract, and `milestone_gate` keeps a milestone shut while an earlier one
has a check that has not passed. The stand-in gateway and broker are the
lead's tests' own (test_lead.py); the models' answers are canned per test.
"""

import hashlib
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
import sizing  # noqa: E402
import test_lead as T  # noqa: E402

KEY = "plan/app/12/20261127T195000Z"
REVIEW = {"verdict": "agree", "reason": "The steps are in order and each criterion has its check."}


def ticket(**changes) -> dict:
    base = {"key": KEY, "kind": "plan", "repo": "app", "issue": 12, "title": "Rework the parser and add a cache and a command",
            "text": "Make reads fast, cache them, and add a command.", "depth": 0, "max_children": 4,
            "limits": {"max_changed_lines": 1000, "starts_alone_up_to": 400}, "declared": {"kind": "", "paths": []}, "similar": [],
            "candidates": [], "findings": []}
    base.update(changes)
    return base


def contract(**changes) -> dict:
    base = {"criteria": [
        {"criterion": "The parser reads a file in large blocks.", "check": "python3 -m unittest tests.test_parser", "pass": "exit 0"},
        {"criterion": "A million lines are read in under two seconds.", "check": "python3 -m unittest tests.test_timing", "pass": "exit 0"},
        {"criterion": "The cache serves a second read of the same file.", "check": "python3 -m unittest tests.test_cache", "pass": "exit 0"}],
        "milestones": [{"title": "Fast reads", "criteria": [1, 2]}, {"title": "The cache", "criteria": [3]}]}
    base.update(changes)
    return base


PLAN = {"plan": "1. Read the parser and its tests.\n2. Read files in large blocks.\n3. Add the timing test.\n4. Add the cache.",
        "done_when": "The timing test reads a million lines in under two seconds."}


class Base(T.Base):
    """The size pass reading a plan ticket, with the contract setting on."""

    def setUp(self):
        super().setUp()
        self.reply = json.dumps({**PLAN, "contract": contract()})
        self.lead = self.make(lead.parse_settings(json.dumps(self.settings_dict(plan_review_model="copilot-gemini-4-neon", done_contract=True))))

        def frontier(model, body):
            if "review the plan for a big ticket" in body["instructions"]:
                return 200, json.dumps(REVIEW)
            return 200, self.reply
        self.frontier = frontier

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "size_check": [ticket(key=f"plan/app/{12 + len(self.taken)}/20261127T195000Z",
                                                                             issue=12 + len(self.taken))]}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def plan_once(self, reply=None) -> dict:
        if reply is not None:
            self.reply = reply
        self.lead.sizing.pass_once()
        return self.taken[-1]


class PlanningRequiresAContract(Base):
    def test_a_whole_contract_is_handed_on_with_the_plan(self):
        sent = self.plan_once()
        self.assertEqual((sent["kind"], sent["decision"]), ("plan", "plan"))
        body = json.loads(sent["body"])
        self.assertEqual(set(body), {"plan", "done_when", "review"}, "the tick's plan shape is unchanged (sizecheck.PLAN_KEYS)")
        self.assertTrue(body["plan"].startswith(PLAN["plan"] + "\n\nDone contract"))
        for row in contract()["criteria"]:
            self.assertIn(f"check: {row['check']}", body["plan"])
        self.assertLess(body["plan"].index("Milestone 1: Fast reads"), body["plan"].index("Milestone 2: The cache"))
        self.assertLessEqual(len(body["plan"]), 4000, "within the tick's limit for a plan")

    def test_a_plan_without_a_contract_is_no_plan(self):
        sent = self.plan_once(json.dumps(PLAN))
        self.assertEqual(sent["decision"], "unknown")
        self.assertIn("without a done contract", sent["body"])
        self.assertTrue(sent["body"].startswith("No plan could be written for this ticket"))

    def test_a_criterion_without_its_check_or_pass_is_no_plan(self):
        rows = contract()["criteria"]
        for broken in ({**rows[0], "check": ""}, {k: v for k, v in rows[0].items() if k != "check"}, {**rows[0], "pass": "  "},
                       {**rows[0], "check": "run it\nand see"}, {**rows[0], "extra": "x"}):
            with self.subTest(broken=broken):
                sent = self.plan_once(json.dumps({**PLAN, "contract": contract(criteria=[broken, *rows[1:]])}))
                self.assertEqual(sent["decision"], "unknown")
                self.assertIn("its done contract", sent["body"])

    def test_milestones_must_cover_every_criterion_once_and_name_only_real_ones(self):
        for milestones in ([], [{"title": "Fast reads", "criteria": [1, 2]}], [{"title": "All", "criteria": [1, 2, 3, 4]}],
                           [{"title": "Fast reads", "criteria": [1, 2]}, {"title": "Again", "criteria": [2, 3]}],
                           [{"title": "Nothing", "criteria": []}, {"title": "All", "criteria": [1, 2, 3]}],
                           [{"title": "All", "criteria": [1, True, 3]}], [{"title": "All", "criteria": ["1", 2, 3]}]):
            with self.subTest(milestones=milestones):
                sent = self.plan_once(json.dumps({**PLAN, "contract": contract(milestones=milestones)}))
                self.assertEqual(sent["decision"], "unknown")

    def test_off_by_default_the_plan_shape_of_today_still_goes(self):
        self.lead = self.make(lead.parse_settings(json.dumps(self.settings_dict(plan_review_model="copilot-gemini-4-neon"))))
        sent = self.plan_once(json.dumps(PLAN))
        self.assertEqual(sent["decision"], "plan")
        self.assertEqual(json.loads(sent["body"])["plan"], PLAN["plan"])
        self.assertEqual(self.plan_once(json.dumps({**PLAN, "contract": {"criteria": []}}))["decision"], "unknown",
                         "a contract that is given is held to its shape even with the setting off")

    def test_the_setting_needs_a_plan_reviewer(self):
        with self.assertRaises(lead.SettingsError):
            lead.parse_settings(json.dumps(self.settings_dict(done_contract=True)))
        self.assertTrue(lead.parse_settings(json.dumps(self.settings_dict(done_contract=True, plan_review_model="copilot-gemini-4-neon"))).done_contract)
        trial = {"model": "gpt-6.2-astra", "until": "2099-01-01"}
        self.assertTrue(lead.parse_settings(json.dumps(self.settings_dict(done_contract=True, trial_review=trial))).done_contract)

    def test_a_contract_no_reviewer_read_is_not_handed_on(self):
        def frontier(model, body):
            if "review the plan for a big ticket" in body["instructions"]:
                return 200, "The plan is fine."          # not the shape asked for: no recorded review
            return 200, self.reply
        self.frontier = frontier
        sent = self.plan_once()
        self.assertEqual(sent["decision"], "unknown")
        self.assertIn("without a recorded review", sent["body"])

    def text_of(self, size: int) -> str:
        """A plan whose text, with the contract, is `size` characters."""
        words = sizing.contract_words(sizing.parse_contract(contract(), lead.text_ok)[0])
        return "1. " + "x" * (size - len(words) - 2 - 3)

    def test_plan_and_contract_share_one_budget_checked_before_review(self):
        sent = self.plan_once(json.dumps({**PLAN, "plan": self.text_of(4000), "contract": contract()}))
        self.assertEqual(sent["decision"], "plan")
        self.assertEqual(len(json.loads(sent["body"])["plan"]), 4000, "at the limit: handed on whole")
        asked = len(self.asked_reviewer())
        sent = self.plan_once(json.dumps({**PLAN, "plan": self.text_of(4001), "contract": contract()}))
        self.assertEqual(sent["decision"], "unknown")
        self.assertIn("together are longer than the 4000 characters", sent["body"])
        self.assertEqual(len(self.asked_reviewer()), asked, "one over: no reviewer is asked")

    def asked_reviewer(self):
        return [c for c in self.frontier_calls() if "review the plan for a big ticket" in c["instructions"]]

    def test_the_setting_is_held_to_its_shape(self):
        for wrong in ("yes", 1, None):
            with self.subTest(wrong=wrong), self.assertRaises(lead.SettingsError):
                lead.parse_settings(json.dumps(self.settings_dict(done_contract=wrong)))


class ReviewerReadsTheSameContract(Base):
    def reviewer_plan(self) -> dict:
        (call,) = [c for c in self.frontier_calls() if "review the plan for a big ticket" in c["instructions"]]
        text = "\n".join(part["text"] for m in call["input"] for part in m["content"])
        found = re.search(r"----- BEGIN PLAN (\w+) -----\n(.*)\n----- END PLAN \1 -----", text, re.S)
        self.assertIsNotNone(found, "the reviewer gets the plan block")
        return json.loads(found.group(2))

    def test_the_reviewer_gets_the_recorded_contract_byte_for_byte(self):
        sent = self.plan_once()
        read = self.reviewer_plan()
        recorded = sizing.parse_contract(contract(), lead.text_ok)[0]
        self.assertEqual(read["contract"], recorded)
        digest = hashlib.sha256(json.dumps(recorded, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(sizing.contract_digest(read["contract"]), digest)
        (logged,) = [e for e in self.log_entries() if e.get("event") == "plan" and e.get("request_id") == sent["request_id"]]
        self.assertEqual(logged["contract"], digest, "the lead's log keeps the digest of the contract the reviewer read")
        self.assertEqual(json.loads(sent["body"])["review"]["reason"], REVIEW["reason"])
        self.assertIn(sizing.contract_words(read["contract"]), json.loads(sent["body"])["plan"], "the plan handed on carries the same contract")

    def test_spaces_inside_a_check_and_its_pass_reach_both_unchanged(self):
        rows = contract()["criteria"]
        spaced = {"criterion": "The log keeps  two spaces  where written.", "check": "grep -c 'a  b' out.txt", "pass": 'prints "a  b"'}
        sent = self.plan_once(json.dumps({**PLAN, "contract": contract(criteria=[spaced, *rows[1:]])}))
        self.assertEqual(sent["decision"], "plan")
        self.assertEqual(self.reviewer_plan()["contract"]["criteria"][0], spaced, "the reviewer reads it as written")
        handed = json.loads(sent["body"])["plan"]
        for line in ("check: grep -c 'a  b' out.txt", 'pass: prints "a  b"', "The log keeps  two spaces  where written."):
            self.assertIn(line, handed)


class MilestoneGate(unittest.TestCase):
    CONTRACT = sizing.parse_contract(contract(), lead.text_ok)[0]

    def gate(self, results):
        return sizing.milestone_gate(self.CONTRACT, results)

    def test_nothing_run_opens_only_the_first(self):
        self.assertEqual(self.gate({}), {"open": 1, "state": "open", "failing": [1, 2], "blocked": [2]})
        self.assertTrue(sizing.may_start(self.CONTRACT, {}, 1))
        self.assertFalse(sizing.may_start(self.CONTRACT, {}, 2))

    def test_a_failed_milestone_blocks_the_next(self):
        for state in ("failed", "error", "unrunnable"):
            with self.subTest(state=state):
                results = {1: "passed", 2: state, 3: "passed"}
                self.assertEqual(self.gate(results), {"open": 1, "state": "failed", "failing": [2], "blocked": [2]})
                self.assertFalse(sizing.may_start(self.CONTRACT, results, 2), "a later check passing does not open it")

    def test_a_check_not_judged_keeps_it_shut_without_calling_it_failed(self):
        self.assertEqual(self.gate({1: "passed", 2: "unchecked"}), {"open": 1, "state": "open", "failing": [2], "blocked": [2]})

    def test_the_next_opens_once_every_check_before_it_passes(self):
        self.assertEqual(self.gate({1: "passed", 2: "passed"})["open"], 2)
        self.assertTrue(sizing.may_start(self.CONTRACT, {1: "passed", 2: "passed"}, 2))
        self.assertEqual(self.gate({1: "passed", 2: "passed", 3: "failed"})["state"], "failed")
        self.assertEqual(self.gate({1: "passed", 2: "passed", 3: "passed"}), {"open": None, "state": "done", "failing": [], "blocked": []})
        self.assertFalse(sizing.may_start(self.CONTRACT, {1: "passed", 2: "passed", 3: "passed"}, 2), "nothing is open once all passed")

    def test_no_identifier_but_a_listed_milestone_may_start(self):
        done = {1: "passed", 2: "passed", 3: "passed"}
        for results in ({}, done):
            for milestone in (None, 0, 3, -1, True, False, "1", 1.0):
                with self.subTest(results=results, milestone=milestone):
                    self.assertFalse(sizing.may_start(self.CONTRACT, results, milestone))
        self.assertFalse(any(sizing.may_start(self.CONTRACT, done, m) for m in (1, 2)), "once all passed, none may start")

    def test_results_that_are_not_a_mapping_pass_nothing(self):
        for results in (None, [1, 2, 3], "passed"):
            with self.subTest(results=results):
                self.assertEqual(self.gate(results)["open"], 1)

    def test_malformed_criterion_ids_cannot_open_the_next_milestone(self):
        for criterion_id in (True, 1.0, "1", 0, 4):
            with self.subTest(criterion_id=criterion_id):
                results = {criterion_id: "passed", 2: "passed"}
                self.assertFalse(sizing.may_start(self.CONTRACT, results, 2))
        self.assertFalse(sizing.may_start(self.CONTRACT, {1: "passed", 2: "passed", "3": "passed"}, 2))
        self.assertTrue(sizing.may_start(self.CONTRACT, {1: "passed", 2: "passed"}, 2))


if __name__ == "__main__":
    unittest.main()
