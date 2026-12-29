"""What became of the plans the reviewer passed (agentlib/planwatch.py)."""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx

import replay
import review
import schedule
from agentlib import config, defects, planwatch, routingwatch, sizecheck, verdict

NOW = datetime(2027, 2, 1, 12, 0, tzinfo=timezone.utc)
BOT = "github-actions[bot]"
OTHER = "copilot-gemini-4-neon"


def family(model: str) -> str:
    found = verdict.model_family(model, {"plan-review": "gpt"})
    return "" if found == "unknown" else found


def plan(n: int, verdict_="agree", model="plan-review", days=20, issue=None) -> dict:
    return {"key": f"plan/app/{issue or n}/202701{n % 28 + 1:02d}T000000Z", "repo": "app", "issue": issue or n, "at": NOW - timedelta(days=days),
            "done_when": f"Test {n} passes.", "model": model, "verdict": verdict_}


def starts(p: dict, count: int) -> list[dict]:
    return [{"kind": "start", "repo": p["repo"], "issue": p["issue"], "at": p["at"] + timedelta(hours=1 + i)} for i in range(count)]


def merge(p: dict, hours=30) -> dict:
    return {"repo": p["repo"], "issue": p["issue"], "at": p["at"] + timedelta(hours=hours)}


class Went(unittest.TestCase):
    def test_badly_well_and_not_settled(self):
        p = plan(1)
        self.assertEqual(planwatch.went(p, starts(p, 1), [merge(p)], NOW), "well")
        self.assertEqual(planwatch.went(p, starts(p, 2), [merge(p)], NOW), "well", "a second attempt is usual here")
        self.assertEqual(planwatch.went(p, starts(p, 3), [merge(p)], NOW), "badly", "merged, after rework")
        self.assertEqual(planwatch.went(p, starts(p, 1), [], NOW), "badly", "not merged in five days")
        self.assertEqual(planwatch.went(p, [], [], NOW), "", "never started: the plan was not tried")
        young = plan(2, days=2)
        self.assertEqual(planwatch.went(young, starts(young, 1), [], NOW), "", "too early to say")

    def test_what_came_before_the_plan_or_after_the_merge_is_not_the_plans(self):
        p = plan(1)
        early = [{"kind": "start", "repo": "app", "issue": 1, "at": p["at"] - timedelta(days=1)}] * 5
        late = [{"kind": "start", "repo": "app", "issue": 1, "at": p["at"] + timedelta(days=4)}] * 5
        self.assertEqual(planwatch.went(p, early + starts(p, 1) + late, [merge(p)], NOW), "well")


class Compare(unittest.TestCase):
    def found(self, both, objected, model="plan-review"):
        """`both` and `objected`: (tickets, of them gone badly)."""
        plans, asked, runs, merged, n = [], {}, [], [], 0
        for (count, bad), said in ((both, "agree"), (objected, "disagree")):
            for i in range(count):
                n += 1
                p = plan(n, model=model)
                plans.append(p); asked[p["key"]] = {"model": OTHER, "verdict": said}
                runs += starts(p, 3 if i < bad else 1); merged.append(merge(p))
        return plans, asked, runs, merged

    def kinds(self, *args):
        return [i["kind"] for i in planwatch.beaten(planwatch.compare(*self.found(*args), family, NOW))]

    def test_worse_where_the_other_family_objected_is_a_ticket(self):
        result = planwatch.compare(*self.found((10, 2), (6, 4)), family, NOW)
        (item,) = planwatch.beaten(result)
        self.assertEqual(item["kind"], "plan_blind_spot")
        self.assertIn("4 of 6 tickets went badly, against 2 of 10", item["said"])
        self.assertIn("plan_blind_spot", [i["kind"] for i in routingwatch.beaten({"plans": result})], "the weekly check carries it")

    def test_no_worse_or_too_few_is_not_and_too_few_says_so(self):
        self.assertEqual(self.kinds((10, 5), (6, 3)), [])
        self.assertEqual(self.kinds((10, 0), (4, 4)), [], "four say nothing yet")
        said = planwatch.summary(planwatch.compare(*self.found((10, 0), (4, 4)), family, NOW))[0]
        self.assertIn("4 of 4", said)
        self.assertIn("Too few to compare yet", said)
        self.assertIn("nothing is known", planwatch.summary(planwatch.compare([], {}, [], [], family, NOW))[0])

    def test_one_familys_reviewer_against_anothers(self):
        a, b = self.found((10, 6), (0, 0)), self.found((10, 1), (0, 0), model=OTHER)
        for p in b[0]:
            p["issue"] += 100
        for line in b[2] + b[3]:
            line["issue"] += 100
        result = planwatch.compare(a[0] + b[0], {}, a[2] + b[2], a[3] + b[3], family, NOW)
        (item,) = planwatch.beaten(result)
        self.assertEqual(item["kind"], "plan_reviewer")
        self.assertIn("a gpt reviewer passed went badly in 6 of 10, a gemini reviewer's in 1 of 10", item["said"])

    def test_a_plan_the_reviewer_objected_to_is_not_its_miss_and_a_ticket_counts_once(self):
        p = plan(1, "disagree")
        self.assertEqual(planwatch.compare([p], {}, starts(p, 3), [], family, NOW)["passed"]["settled"], 0)
        first, last = plan(1, days=30), {**plan(2, days=20, issue=1)}
        self.assertEqual(planwatch.compare([first, last], {}, starts(last, 1), [merge(last)], family, NOW)["passed"], {"settled": 1, "badly": 0, "share": 0.0})


class Asking(unittest.TestCase):
    WORDS = {"plan": "1. Read the parser.\n2. Add the test.", "done_when": "The parser test passes.", "review": {"model": "plan-review", "verdict": "agree", "reason": "Fine."}}

    def test_the_plan_is_read_back_from_the_receipt_the_engine_writes(self):
        body = sizecheck.plan_words(self.WORDS) + "\n\n<!-- agent-split-note key=x -->"
        comments = [{"user": {"login": "somebody"}, "body": body}, {"user": {"login": BOT}, "body": body}]
        self.assertEqual(planwatch.receipt(comments, "The parser test passes.", (BOT,)), {"plan": self.WORDS["plan"], "done_when": "The parser test passes."})
        self.assertIsNone(planwatch.receipt(comments[:1], "The parser test passes.", (BOT,)), "only the engine's own words")
        self.assertIsNone(planwatch.receipt(comments, "Another plan's check.", (BOT,)))

    def test_its_line_is_written_and_read_back_once_and_not_a_planted_defect(self):
        key = "plan/app/7/20270101T000000Z"
        lines = [{"user": {"login": BOT}, "body": planwatch.comment(key, OTHER, v, 5), "created_at": "2027-01-02T00:00:00Z"} for v in ("disagree", "agree")]
        self.assertEqual(planwatch.seconds(lines, BOT), {key: {"model": OTHER, "verdict": "disagree"}})
        self.assertEqual(planwatch.seconds(lines, "somebody"), {})
        self.assertEqual(defects.lines(lines, BOT), [])
        for bad in (("plan/app/x/1", OTHER, "agree"), (key, "a b", "agree"), (key, OTHER, "maybe")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                planwatch.comment(*bad, 5)

    def test_each_plan_is_asked_about_once_newest_first(self):
        found = [plan(n, days=30 - n) for n in range(1, 8)]
        self.assertEqual([p["issue"] for p in planwatch.due(found, {found[-1]["key"]: {}}, NOW)], [6, 5, 4, 3])

    def test_the_other_family_is_asked_alone_with_the_leads_prompt_and_a_long_reason_is_no_matter(self):
        cfg = dataclasses.replace(fx.cfg(), review_plan_second_model=OTHER)
        item = {"key": "plan/app/7/20270101T000000Z", "ticket": {"title": "T"}, "plan": {"plan": "1. X", "done_when": "Y"}}
        seen = []

        def ask(cfg_, text, key, models, instructions="", schema=None):
            seen.append((models, instructions, text))
            return "ok", "", json.dumps({"verdict": "disagree", "reason": "long " * 400})
        with mock.patch.object(review, "ask_gate", ask):
            self.assertEqual(replay.ask_plans(cfg, [item], "k"), [{"key": item["key"], "model": OTHER, "verdict": "disagree"}])
            self.assertEqual(replay.ask_plans(dataclasses.replace(cfg, review_plan_second_model=""), [item], "k"), [], "switched off")
        self.assertEqual(seen[0][0], (OTHER,))
        self.assertIn("You review the plan for a big ticket", seen[0][1])
        with mock.patch.object(review, "ask_gate", lambda *a, **k: ("ok", "", "I like it.")):
            self.assertEqual(replay.ask_plans(cfg, [item], "k"), [], "no verdict, no line: asked again tomorrow")

    def test_the_file_step_takes_only_the_configured_models_word(self):
        cfg = dataclasses.replace(fx.cfg(), review_plan_second_model=OTHER)
        (said,) = schedule.file_plan_seconds(cfg, None, [{"key": "plan/app/7/20270101T000000Z", "model": "somebody-else", "verdict": "agree"}], 5, NOW)
        self.assertIn("was not written", said)

    def test_the_model_job_can_ask_from_the_copy_it_works_in(self):
        # Until 25 December 2026 the job's copy of this repository had no lead/prompts, and every experiments run ended there.
        cfg = dataclasses.replace(fx.cfg(), review_plan_second_model=OTHER)
        item = {"key": "plan/app/7/20270101T000000Z", "ticket": {"title": "T"}, "plan": {"steps": ["one"]}}
        with tempfile.TemporaryDirectory() as area:
            schedule._copy_control(area)
            copy, seen = os.path.join(area, "control"), []
            with mock.patch.object(config, "repo_root", lambda: copy), \
                    mock.patch.object(review, "ask_gate", lambda *a, **k: (seen.append(k["instructions"]), ("ok", "", "no verdict"))[1]):
                replay.ask_plans(cfg, [item], "k")
        self.assertEqual(len(seen), 1)
        self.assertIn("You review the plan for a big ticket", seen[0])


if __name__ == "__main__":
    unittest.main()
