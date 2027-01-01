"""The scope judge's measure (agentlib/measures.py `scope`; ticket 1206,
control#5911): its block, its cases (the gate's out-of-scope findings and
approvals, the owner's merges and closes), its bar, and its scorecard."""

import hashlib
import json
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import markers, measures, scopejudge

SCOPE = {"measure": "scope", "findings": 4, "approved": 20, "owner": 10, "should": "agree with the owner on 80% and veto at most 5% of approvals"}
STANDINS = {"measure": "standins", "findings": 4, "approved": 2, "should": "flag half the stand-in findings"}


def body(found):
    return "### What\nThe scope judge, measured.\n\n## Measure\n\n```json\n" + json.dumps(found) + "\n```\n"


def review(n, verdict, risk="medium", reasons=(), engine="gate", by=""):
    return markers.ReviewEntry("app", n, f"{n:040x}", verdict, risk, reasons=list(reasons), at=markers.parse_time(f"2026-12-01T{n:02d}:00:00Z"),
                               base="b" * 40, run=100 + n, engine=engine, by=by)


def decision(n, what, by="owner-login", **over):
    return {"repo": "app", "issue": n, "pull": 100 + n, "commit": f"{n:040x}", "base": "b" * 40, "decision": what, "by": by,
            "at": f"2026-12-01T{n:02d}:00:00Z", **over}


class Block(unittest.TestCase):
    def test_a_scope_measure_names_its_owner_cases(self):
        # Written as a person would, keys in any order and the line spread out: the parser reads the numbers and folds the words.
        raw = ('### What\n\n## Measure\n\n```json\n{"should": "  agree with   the owner\\non 80%  ", "owner": 12, "approved": 20,'
               ' "measure": "scope", "findings": 40}\n```\n')
        self.assertEqual(measures.parse(raw), {"measure": "scope", "findings": 40, "approved": 20, "owner": 12, "should": "agree with the owner on 80%"})
        self.assertEqual(measures.parse(body({**SCOPE, "findings": 64}))["findings"], 64, "the largest finding count is taken")
        for bad in ({k: v for k, v in SCOPE.items() if k != "owner"}, {**SCOPE, "owner": 0}, {**SCOPE, "owner": measures.MAX_OWNER + 1},
                    {**SCOPE, "owner": True}, {**SCOPE, "owner": "10"}, {**SCOPE, "extra": 1}):
            self.assertIsNone(measures.parse(body(bad)), bad)

    def test_the_stand_in_measure_is_as_it_was(self):
        # A stand-in block of the shape it had before the scope kind (tests/test_experiments.py MEASURE) still reads, with no owner added.
        raw = ('## Measure\n\n```json\n{"measure": "standins", "findings": 3, "approved": 1, "should": " flag  half "}\n```\n')
        self.assertEqual(measures.parse(raw), {"measure": "standins", "findings": 3, "approved": 1, "should": "flag half"})
        self.assertIsNone(measures.parse(body({**STANDINS, "owner": 3})), "owner belongs to the scope measure only")

    def test_a_changed_owner_count_is_a_new_version(self):
        self.assertNotEqual(measures.fingerprint(SCOPE), measures.fingerprint({**SCOPE, "owner": 11}))
        # A stand-in measure keeps the version the code before the scope kind gave it (origin/main's measures.fingerprint: the
        # sha256 of its three keys, sorted, cut to 16 hex digits), so no stand-in measure the Experiments ledger scored is scored again.
        # A version that took `owner` in, or any key beyond those three, would differ here.
        def before(measure):
            raw = json.dumps({"approved": measure["approved"], "findings": measure["findings"], "measure": measure["measure"]})
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        for measure in (STANDINS, {**STANDINS, "findings": 64, "approved": 0}, {**STANDINS, "should": "something else"}):
            self.assertEqual(measures.fingerprint(measure), before(measure), measure)


class Cases(unittest.TestCase):
    def test_the_gates_out_of_scope_findings_and_approvals(self):
        scope = "[new] Unrelated change: `src/util.py:3` renames helpers the issue did not ask for."
        entries = [review(1, "request_changes", reasons=[scope]), review(2, "request_changes", reasons=["[new] Swallowed error: `a.py:1`."]),
                   review(3, "approve", "low"), review(4, "request_changes", reasons=["[new] A drive-by reformat of `b.py`."]),
                   review(5, "request_changes", reasons=[scope], engine="scope"), review(6, "approve", "low", by="round_rule"),
                   review(7, "approve", "low")]
        flagged, clean = measures.scope_cases(entries, 4, 20)
        self.assertEqual([c["issue"] for c in flagged], [4, 1], "newest first; the gate's own verdicts only")
        self.assertEqual([c["issue"] for c in clean], [7, 3])
        self.assertEqual(measures.standin_cases(entries, 4, 20)[0], [], "a scope finding is not a stand-in finding")

    def test_the_owners_merges_and_closes(self):
        decisions = [decision(1, "merged"), decision(2, "closed"), decision(3, "merged", by="someone-else"), decision(4, "reopened"),
                     decision(5, "merged", commit="nope"), decision(6, "closed", by="Owner-Login"), decision(7, "merged", pull=True),
                     {**decision(8, "merged"), "commit": f"{1:040x}"}, "not a record", decision(9, "merged", at=None)]
        cases = measures.owner_cases(decisions, ["owner-login"], 10)
        self.assertEqual([(c["issue"], c["wanted"]) for c in cases], [(8, "pass"), (6, "veto"), (2, "veto")],
                         "newest first, the owner's only (any case), each commit once")
        self.assertEqual(cases[0]["set"], "owner")
        self.assertEqual(len(measures.owner_cases(decisions, ["owner-login"], 1)), 1)
        self.assertEqual(measures.owner_cases(decisions, [], 10), [], "no owner named: no case")

    def test_a_commit_or_base_that_is_not_text_is_left_out(self):
        # A 40-digit number reads as 40 hex digits once made a string; it is still no commit id.
        number = int("1" * 40)
        decisions = [decision(1, "merged", commit=number), decision(2, "merged", base=number), decision(3, "closed")]
        self.assertEqual([c["issue"] for c in measures.owner_cases(decisions, ["owner-login"], 10)], [3])


def results(agreed, owner, false, approved=20, caught=2, findings=4):
    out = {f"f{n}": {"set": "findings", "flagged": n < caught} for n in range(findings)}
    out.update({f"a{n}": {"set": "approved", "flagged": n < false} for n in range(approved)})
    # Half the owner's decisions are closes; the judge gets the first `agreed` right.
    for n in range(owner):
        wanted = "veto" if n % 2 else "pass"
        right = n < agreed
        out[f"o{n}"] = {"set": "owner", "wanted": wanted, "flagged": (wanted == "veto") == right}
    return out


class Decide(unittest.TestCase):
    def test_passes_at_80_percent_agreement_and_5_percent_false_vetoes(self):
        outcome, why, numbers = measures.decide(SCOPE, results(8, 10, 1))
        self.assertEqual(outcome, "kept", why)
        self.assertEqual((numbers["owner"], numbers["agreed"], numbers["approved"], numbers["false_hits"], numbers["caught"]), (10, 8, 20, 1, 2))
        self.assertTrue(scopejudge.passed(numbers), "what the ledger keeps is what the judge's hold reads")

    def test_fails_below_the_bar(self):
        self.assertEqual(measures.decide(SCOPE, results(7, 10, 0))[0], "dropped")
        outcome, why, _numbers = measures.decide(SCOPE, results(10, 10, 2))
        self.assertEqual(outcome, "dropped")
        self.assertIn("at most 5% false vetoes", why)

    def test_too_few_cases(self):
        outcome, why, _numbers = measures.decide(SCOPE, results(0, 0, 0))
        self.assertEqual(outcome, "dropped")
        self.assertIn("too few cases", why)
        self.assertEqual(measures.decide(SCOPE, results(10, 10, 0, approved=0))[0], "dropped")

    def test_the_stand_in_decision_is_unchanged(self):
        self.assertEqual(measures.decide(STANDINS, {"f": {"set": "findings", "flagged": True}, "a": {"set": "approved", "flagged": False}})[0], "kept")


class Scorecard(unittest.TestCase):
    def test_it_shows_the_agreement_and_the_false_vetoes(self):
        found = results(8, 10, 1)
        outcome, why, _numbers = measures.decide(SCOPE, found)
        card = measures.scorecard("agents", 41, SCOPE, outcome, why, found)
        self.assertIn("Agreement with the owner: 8 of 10 (80%; at least 80%).", card)
        self.assertIn("False vetoes on approved changes: 1 of 20 (5%; at most 5%).", card)
        self.assertIn("| o1 | owner (closed) |", card)
        self.assertIn("| o0 | owner (merged) |", card)

    def test_the_stand_in_card_has_no_scope_numbers(self):
        card = measures.scorecard("agents", 41, STANDINS, "kept", "w", {"f": {"set": "findings", "flagged": True}})
        self.assertNotIn("Agreement with the owner", card)


if __name__ == "__main__":
    unittest.main()
