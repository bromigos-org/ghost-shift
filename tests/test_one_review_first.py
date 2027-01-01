"""While no second reviewer can answer, the tickets one review lands start
first (agentlib/onereview.py; business.yml `review.one_review_first`;
docs/how-it-works.md, "One review first while the second seat is out").

On 2026-12-24 every model of the second seat was on a spent plan until 26
December, and 52 finished changes waited for it, about 78 more a day. Starting
the tickets that need no second company first lands work today; the others
still start when places are free, and nothing about approvals changes.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA

from agentlib import config, globs, markers, onereview, planner, spentplans, workorder

LISTS = "1a2b3c4d5e6f"
WEEK = NOW + timedelta(days=2)
HIGH_RISK = ("*session*", "**/helm/**", "**/ansible/**", ".github/**")


def cfg(on=True, lists=LISTS):
    return SimpleNamespace(review_one_review_first=on, review_lists=lists, review_second_skips_plain=True,
                           high_risk=lambda path: any(globs.match_any_segment(p, path, ignore_case=True) for p in HIGH_RISK))


def line(minutes, engine="second", plans=f"copilot, chatgpt until {markers.iso(WEEK)}", lists=LISTS, error=spentplans.CODE):
    text = f"no gate model could serve (plans spent (lists {lists}): {plans}; copilot-gemini-4-neon: the gateway answered HTTP 402)"
    return markers.ReviewEntry("agents", 7, SHA, "unavailable", "unknown", error, [text], NOW - timedelta(minutes=minutes), run=11, engine=engine)


def ticket(body):
    return {"body": body, "title": "t", "labels": []}


class FinishedChanges(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "finished-changes.json")
            if text is not None:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
            return onereview.finished(path)

    def test_the_file_names_the_tickets_by_their_number_on_the_forge(self):
        self.assertEqual(self.read('{"100123": "scripts/work.py"}'), {100123: "scripts/work.py"})
        self.assertEqual(self.read(None), {})
        for wrong in ('["100123"]', '{"4177": "scripts/work.py"}', '{"100123": ""}', '{"x": "a"}', "{"):
            with self.assertRaises(ValueError, msg=wrong):
                self.read(wrong)

    def test_the_one_that_is_kept_here_can_be_read(self):
        onereview.finished()

    def test_only_a_ticket_of_the_control_repository_is_meant(self):
        with mock.patch.object(onereview, "finished", lambda: {100123: "scripts/work.py"}):
            item = {**ticket("Reword docs/lead.md."), "number": 100123}
            self.assertEqual(onereview.asks_second(cfg(), item, True), "scripts/work.py")
            self.assertEqual(onereview.asks_second(cfg(), item, False), "")


class TheSwitch(unittest.TestCase):
    def test_on_unless_business_yml_says_false(self):
        """The key is left out of business.yml: the store, Leads and brokers already running refuse a key they do not know."""
        self.assertTrue(config.parse(fx.BUSINESS).review_one_review_first)
        self.assertFalse(config.parse(fx.BUSINESS.replace("review:\n", "review:\n  one_review_first: false\n", 1)).review_one_review_first)
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS.replace("review:\n", "review:\n  one_review_first: sometimes\n", 1))


class WhichTicketsNeedTwo(unittest.TestCase):
    def test_a_gated_path_of_the_control_repository_needs_two(self):
        self.assertTrue(onereview.needs_two(cfg(), ticket("Change `scripts/work.py` so it says why."), True))

    def test_the_same_path_elsewhere_is_no_gated_one(self):
        self.assertFalse(onereview.needs_two(cfg(), ticket("Change `scripts/work.py` so it says why."), False))

    def test_a_high_risk_path_needs_two_in_any_repository(self):
        self.assertTrue(onereview.needs_two(cfg(), ticket("Raise the limit in helm/lead/values.yaml."), False))
        self.assertTrue(onereview.needs_two(cfg(), ticket("Fix sessions/progress.py."), True))

    def test_text_that_steers_ghosts_needs_two(self):
        self.assertTrue(onereview.needs_two(cfg(), ticket("Reword lead/prompts/triage.md."), True))

    def test_a_document_a_new_test_or_no_named_file_need_one(self):
        self.assertFalse(onereview.needs_two(cfg(), ticket("Explain it in docs/lead.md and pin it with tests/test_lead_words.py."), True))
        self.assertFalse(onereview.needs_two(cfg(), ticket("Make the page load faster."), True))

    def test_the_may_edit_lines_go_before_the_text(self):
        body = "agent-may-edit: docs/lead.md\n\nThe old note in helm/lead/values.yaml is wrong."
        self.assertFalse(onereview.needs_two(cfg(), ticket(body), False))


class WhenTheSeatIsOut(unittest.TestCase):
    def out(self, *lines, lists=LISTS, answered=lambda plan, since: False):
        return onereview.out(list(lines), lists, None, answered, NOW)

    def test_out_until_the_first_reset_of_the_newest_second_seat_line(self):
        self.assertEqual(self.out(line(300), line(20)), WEEK)

    def test_not_out_without_such_a_line(self):
        self.assertIsNone(self.out())
        self.assertIsNone(self.out(line(20, engine="gate")), "a gate line is no word on the second seat")
        self.assertIsNone(self.out(line(20, error="engine")), "a model that failed for another reason")

    def test_it_ends_when_a_plan_answers_the_reviewers_change_or_the_reset_passes(self):
        self.assertIsNone(self.out(line(20), answered=lambda plan, since: plan == "copilot"))
        self.assertIsNone(self.out(line(20), lists="ffffffffffff"))
        passed = f"chatgpt until {markers.iso(NOW - timedelta(minutes=1))}, copilot"
        self.assertIsNone(self.out(line(20, plans=passed)))


def candidate(number, body, labeled="2026-12-24T01:00:00Z", name="agents"):
    item = {"number": number, "body": body, "title": f"ticket {number}", "labels": []}
    return (labeled, name, number, {"name": name}, "someone", 0, "e", "t", False, item, [])


class TheStartOrder(unittest.TestCase):
    def planner(self, lines=(), on=True, asked=()):
        p = SimpleNamespace(cfg=cfg(on), review_lines=list(lines), now=NOW, control="agents", open_issues={},
                               chatgpt_reset=lambda: None, plan_answered=lambda plan, since: False, trial_behind=lambda name, at: 0,
                               start_facts=lambda name, number, item, at: SimpleNamespace(asked=number in asked))
        p.second_out = lambda: planner._Planner.second_out(p)
        return p

    def order(self, p, candidates, order=None, facts=None):
        p.front_and_filler = lambda c, order, facts: planner._Planner.front_and_filler(p, c, order, facts)
        planner._Planner.one_review_first(p, candidates, order, facts or {})
        return [c[2] for c in candidates]

    def candidates(self):
        return [candidate(1, "Fix scripts/work.py."), candidate(2, "Say it in docs/lead.md."), candidate(3, "Fix helm/lead/values.yaml."),
                candidate(4, "Make the page faster.")]

    def test_one_review_first_each_group_in_its_own_order(self):
        self.assertEqual(self.order(self.planner([line(20)]), self.candidates()), [2, 4, 1, 3])

    def test_what_the_owner_asked_for_keeps_its_place_in_front(self):
        self.assertEqual(self.order(self.planner([line(20)], asked={3}), self.candidates()), [3, 2, 4, 1])

    def test_nothing_moves_while_a_second_seat_can_answer_or_when_switched_off(self):
        self.assertEqual(self.order(self.planner(), self.candidates()), [1, 2, 3, 4])
        self.assertEqual(self.order(self.planner([line(20)], on=False), self.candidates()), [1, 2, 3, 4])

    def test_a_persons_mark_and_the_systems_own_proposals_keep_their_places(self):
        cands = self.candidates()
        facts = {("agents", 1): workorder.Facts(ref="control#1", priority="high"), ("agents", 2): workorder.Facts(ref="control#2", filler=True),
                 ("agents", 3): workorder.Facts(ref="control#3"), ("agents", 4): workorder.Facts(ref="control#4")}
        order = workorder.Order("2026-12-24", facts={f.ref: f for f in facts.values()})
        self.assertEqual(self.order(self.planner([line(20)]), cands, order, facts), [1, 4, 3, 2],
                         "a person's high first; the unaccepted proposal last, though one review lands it")


if __name__ == "__main__":
    unittest.main()
