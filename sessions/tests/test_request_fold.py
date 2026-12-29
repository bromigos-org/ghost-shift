"""Sibling requests fold within one company, never across (sessions/requestfold.py;
docs/sessions.md, "Sibling requests fold within one company").

Both companies split a ticket called `app#20` into parts 21 and 22, so their
`part_of` edges match exactly: only the company tells the two pairs apart.
No database: the rule is pure."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import requestfold as F  # noqa: E402

QUESTION = "Should the failing check `lint (sessions)` be fixed in this part or the one before it?"
DETAIL = "The check fails on sessions/requestfold.py:12 in both parts."
OPTIONS = [{"id": "here", "label": "Fix it here", "effect": "This part fixes it", "kind": "choose"},
           {"id": "before", "label": "Fix it in the part before", "effect": "This part waits", "kind": "alternative"}]


def card(tenant: str, n: int) -> str:
    return f"ses-{tenant}-{n}"


def edges_for(tenant: str) -> list:
    """Parts 21 and 22 of the company's ticket app#20, as the tick sends them."""
    return [{"tenant": tenant, "session": card(tenant, n), "kind": "part_of", "to": {"kind": "ticket", "ref": "app#20"}, "removed_at": None}
            for n in (21, 22)]


def ask(tenant: str, n: int, rid: str, question: str = QUESTION, **more) -> dict:
    return {"tenant": tenant, "id": rid, "session": card(tenant, n), "question": question, "detail": DETAIL,
            "options": OPTIONS, "multi": False, "state": "open", **more}


EDGES = edges_for("bromigos") + edges_for("northwind")


class OneCompany(unittest.TestCase):
    """The control: inside one company the same question folds, so the
    company tests below are not passing only because nothing ever folds."""

    def test_a_siblings_same_question_folds_and_both_get_the_answer(self):
        first, second = ask("bromigos", 21, "req_b1"), ask("bromigos", 22, "req_b2")
        self.assertIs(F.fold_into(second, [first], EDGES), first)
        self.assertEqual(F.receivers(first, [first, second], {"req_b2": "req_b1"}),
                         [("bromigos", card("bromigos", 21)), ("bromigos", card("bromigos", 22))])

    def test_a_question_that_differs_only_in_case_stays_separate(self):
        first, second = ask("bromigos", 21, "req_b1"), ask("bromigos", 22, "req_b2", question=QUESTION.replace("lint", "Lint"))
        self.assertIsNone(F.fold_into(second, [first], EDGES))

    def test_a_removed_edge_makes_no_sibling(self):
        edges = [dict(e, removed_at="2026-12-23T10:00:00Z") if e["session"] == card("bromigos", 22) else e for e in EDGES]
        self.assertIsNone(F.fold_into(ask("bromigos", 22, "req_b2"), [ask("bromigos", 21, "req_b1")], edges))


class TwoCompanies(unittest.TestCase):
    """Matching sibling edges in both companies: everything but the company matches."""

    def setUp(self):
        self.bromigos = ask("bromigos", 21, "req_b1")
        self.northwind = ask("northwind", 22, "req_n1")

    def test_only_the_company_keeps_them_apart(self):
        """Northwind's request and its card's edge, moved into Bromigos and
        changed in nothing else, fold into Bromigos' request: so the tests
        below stay separate by the company alone, not by another field."""
        moved = dict(self.northwind, tenant="bromigos")
        edges = EDGES + [dict(e, tenant="bromigos") for e in EDGES if e["tenant"] == "northwind" and e["session"] == self.northwind["session"]]
        self.assertIs(F.fold_into(moved, [self.bromigos], edges), self.bromigos)
        self.assertEqual(F.receivers(self.bromigos, [self.bromigos, moved], {"req_n1": "req_b1"}),
                         [("bromigos", card("bromigos", 21)), ("bromigos", card("northwind", 22))])

    def test_neither_company_folds_into_the_others_request(self):
        self.assertFalse(F.siblings(self.northwind, self.bromigos, EDGES))
        self.assertIsNone(F.fold_into(self.northwind, [self.bromigos], EDGES))
        self.assertIsNone(F.fold_into(self.bromigos, [self.northwind], EDGES))

    def test_neither_company_receives_the_others_answer(self):
        folds = {}
        for new, open_ in ((self.northwind, [self.bromigos]), (self.bromigos, [self.northwind])):
            target = F.fold_into(new, open_, EDGES)
            if target:
                folds[new["id"]] = target["id"]
        both = [self.bromigos, self.northwind]
        self.assertEqual(F.receivers(self.bromigos, both, folds), [("bromigos", card("bromigos", 21))])
        self.assertEqual(F.receivers(self.northwind, both, folds), [("northwind", card("northwind", 22))])

    def test_a_fold_that_names_the_other_company_still_delivers_nothing_there(self):
        """However a fold came to be written, the answer stays in its company."""
        both = [self.bromigos, self.northwind]
        self.assertEqual(F.receivers(self.bromigos, both, {"req_n1": "req_b1"}), [("bromigos", card("bromigos", 21))])
        self.assertEqual(F.receivers(self.northwind, both, {"req_b1": "req_n1"}), [("northwind", card("northwind", 22))])

    def test_a_card_folds_into_its_own_companys_sibling_past_the_others_older_one(self):
        """Northwind's request is older and listed first; Bromigos' part 22 still
        folds into Bromigos' part 21, and the answer goes to Bromigos alone."""
        northwind_21 = ask("northwind", 21, "req_n0")
        second = ask("bromigos", 22, "req_b2")
        open_ = [northwind_21, self.northwind, self.bromigos]
        self.assertIs(F.fold_into(second, open_, EDGES), self.bromigos)
        folds = {"req_b2": "req_b1"}
        self.assertEqual(F.receivers(self.bromigos, open_ + [second], folds),
                         [("bromigos", card("bromigos", 21)), ("bromigos", card("bromigos", 22))])
        self.assertEqual(F.receivers(northwind_21, open_ + [second], folds), [("northwind", card("northwind", 21))])


if __name__ == "__main__":
    unittest.main()
