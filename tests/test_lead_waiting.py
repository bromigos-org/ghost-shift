"""The lead's waiting requests, picked by kind (agentlib/policy.py `waiting`):
an answer is found however many requests of other kinds wait before it. On
2026-12-28 the size check looked at the first 30 of 108 alone, and eight tickets
started whole with "did not answer" though the lead had answered.

Business-neutral: every fixture here is made up."""

import glob
import os
import re
import unittest
from collections import Counter
from unittest import mock

import fake_github as fx
import test_founder_questions as tfq
import test_groom
import test_keeper
import test_lead_restart
import test_lead_tickets
import test_linear as tl
import test_sizecheck as ts
import test_split_parts
import test_triage_lead
import test_unstick
from fake_github import NOW

from agentlib import planner, policy as policies

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WAITING = 108                          # as many as the broker served on 2026-12-28
WANTED = "9" * 32


def others(kind="keep") -> list:
    """The 107 that wait before the wanted one, of another kind."""
    if kind == "keep":
        return [test_unstick.request(f"app#{200 + n}", request_id=f"{n:032x}") for n in range(1, WAITING)]
    return [test_keeper.request(f"app#{200 + n}", request_id=f"{n:032x}") for n in range(1, WAITING)]


def one_of_each() -> dict:
    """One valid request of every kind the tick reads."""
    return {
        "size": ts.size_request(request_id=WANTED),
        "plan": ts.plan_request(request_id=WANTED),
        "ticket": test_lead_tickets.ticket(request_id=WANTED),
        "triage": test_triage_lead.triage_request("ghost/9/author/1", request_id=WANTED),
        "words": test_groom.Words.request(None, request_id=WANTED),
        "parts": test_split_parts.Split.request(None, request_id=WANTED),
        "keep": test_keeper.request(request_id=WANTED),
        "unstick": test_unstick.request(request_id=WANTED),
        "restart": test_lead_restart.restart_request(request_id=WANTED),
        "question": tfq.asked_request(f"linear/{tl.uid(41)}", "Which markets first?", request_id=WANTED),
    }


class Kinds(unittest.TestCase):
    def test_the_last_of_108_is_found_for_every_kind(self):
        for kind, wanted in one_of_each().items():
            with self.subTest(kind):
                lead = {"requests": [*others(kind), wanted]}
                self.assertEqual(len(lead["requests"]), WAITING)
                self.assertEqual(policies.waiting(lead, kind), [wanted])

    def test_several_kinds_in_the_order_served_and_nothing_else(self):
        size, plan = ts.size_request(), ts.plan_request()
        self.assertEqual(policies.waiting({"requests": [plan, "x", None, {"kind": "keep"}, size]}, "size", "plan"), [plan, size])
        for none in (None, {}, {"requests": None}, {"requests": []}):
            self.assertEqual(policies.waiting(none, "size"), [])

    def test_the_whole_plan_hands_the_last_of_108_to_its_own_step(self):
        """`handle_lead`, the reader of every kind: each comes to its step once, wherever it stands."""
        steps = {"ticket": "lead_ticket", "triage": "lead_triage", "size": "lead_size", "plan": "lead_size", "restart": "lead_restart"}
        held = {"keep": "keep_requests", "unstick": "unstick_requests", "words": "words_requests", "parts": "parts_requests", "question": "question_requests"}
        for kind, wanted in one_of_each().items():
            with self.subTest(kind):
                gh = fx.FakeGitHub()
                gh.add_repo("app")
                made = planner._Planner(fx.cfg(), gh, NOW, 0, ())
                made.lead = {"requests": [*others(kind), wanted], "policy": ts.pol(), "autostart": True}
                with mock.patch.multiple(planner._Planner, **{step: mock.DEFAULT for step in set(steps.values())}) as called:
                    made.handle_lead()
                if kind in steps:
                    got = [call.args[0]["request_id"] for call in called[steps[kind]].call_args_list]
                else:
                    box = getattr(made, held[kind])
                    got = [r["request_id"] for r in (box if isinstance(box, list) else [r for rows in box.values() for r in rows])]
                self.assertEqual(got.count(WANTED), 1, made.warnings)

    def test_no_reader_cuts_the_list_before_it_picks(self):
        """`waiting` is the way to pick by kind: no other code takes a slice of the whole list."""
        cut = re.compile(r'get\("requests"\)[^\n]*\)\s*\[[^\]\n]*:[^\]\n]*\]')
        found = []
        for path in glob.glob(os.path.join(ROOT, "scripts", "**", "*.py"), recursive=True):
            with open(path, encoding="utf-8") as handle:
                found += [f"{os.path.relpath(path, ROOT)}: {line.strip()}" for line in handle if cut.search(line)]
        self.assertEqual(found, [])


class Answers(unittest.TestCase):
    plan = ts.Planning.plan
    of = ts.Planning.of

    def setUp(self):
        ts.Planning.setUp(self)

    def told(self, p) -> list:
        """What the lead is told of the wanted request; no request is ever told twice."""
        twice = [k for k, n in Counter(r["request_id"] for r in p["lead_results"]).items() if n > 1]
        self.assertEqual(twice, [])
        return [r["rule"] for r in p["lead_results"] if r["request_id"] == WANTED]

    def test_the_size_answer_behind_107_is_used_even_past_the_wait(self):
        for hours in (0, 2):
            with self.subTest(hours):
                at = fx.ago(hours=hours) if hours else ts.LABELLED
                self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=at)]
                made = f"size/app/12/{ts.markers.epoch_of(ts.markers.parse_time(at))}"
                p = self.plan(*others(), ts.size_request(key=made, request_id=WANTED))
                (size,) = self.of(p, "size")
                self.assertEqual((size["outcome"], size["rule"], size["request_id"]), ("split", "split", WANTED))
                self.assertEqual(self.told(p), ["size.split"])
                self.assertEqual(self.of(p, "work"), [], "it does not start whole")

    def test_the_plan_behind_107_starts_its_ticket(self):
        big = ts.split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=5))
        p = self.plan(*others(), ts.plan_request(request_id=WANTED), split=[big])
        (size,) = self.of(p, "size")
        self.assertEqual((size["key"], size["outcome"], size["rule"]), (ts.PLAN_KEY, "whole", "plan.in"))
        self.assertEqual(len(self.told(p)), 1)

    def test_the_narrowing_behind_107_is_used(self):
        self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(hours=1))]
        body = ts.answer(children=ts.PARTS[:1], reason="Faster reads alone would have passed.")
        p = self.plan(*others(), ts.size_request(ts.NARROW, body=body, request_id=WANTED),
                      reviews=ts.Narrowing.rejected(self), runs=ts.Narrowing.runs(self))
        self.assertEqual([(a["key"], a["request_id"]) for a in self.of(p, "size")], [(ts.NARROW, WANTED)])
        self.assertEqual(len(self.told(p)), 1)

    def test_served_again_it_is_told_the_same_and_decided_once(self):
        """The tick died before it told the broker: the next one finds the line and only answers."""
        p = self.plan(*others(), ts.size_request(request_id=WANTED), split=[ts.split_line(outcome="whole", rule="split.whole", children=[])])
        self.assertEqual(self.of(p, "size"), [])
        self.assertEqual(self.told(p), ["size.whole"])

    def test_two_answers_to_one_question_are_one_decision(self):
        p = self.plan(ts.size_request(request_id="8" * 32), *others(), ts.size_request(request_id=WANTED))
        self.assertEqual(len(self.of(p, "size")), 1)
        self.assertEqual(self.told(p), ["size.split"])


if __name__ == "__main__":
    unittest.main()
