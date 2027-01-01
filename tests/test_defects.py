"""Planted defects (agentlib/defects.py; ticket 998, control#1311): code
plants one known defect in a merged change, the experiments job asks each
reviewer about it, code judges whether the reviewer found it, the Planted
defects ledger keeps one line per defect and reviewer, and
`scripts/defects.py check` (the work of the `defects check` command, docs/cli.md) prints
the planted defects with their detection status and each reviewer's miss
rate.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

from agentlib import defects

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import defects as defects_cli  # noqa: E402
import replay  # noqa: E402
import schedule as schedule_steps  # noqa: E402

DIFF = ("diff --git a/src/parse.py b/src/parse.py\n"
        "@@ -10,3 +10,8 @@ def parse(text):\n"
        "     rows = []\n"
        "+    if not text:\n"
        "+        raise ValueError(\"empty\")\n"
        "+    for row in text.splitlines():\n"
        "+        rows.append(row)\n"
        "+    return rows\n"
        "     # the end\n"
        "diff --git a/tests/test_parse.py b/tests/test_parse.py\n"
        "@@ -1,1 +1,3 @@\n"
        " import unittest\n"
        "+    assert parse('a') == ['a']\n"
        "+    raise SystemExit\n")


def line(case="app#7", reviewer="gate", status="caught", days_ago=1, kind="swallowed_error", user=ACTIONS_BOT):
    planted = {"kind": kind, "file": "src/parse.py", "line": 12, "before": "        raise ValueError(\"empty\")", "after": "        pass"}
    return {"body": defects.comment(case, planted, reviewer, status, 4_000_001), "user": {"login": user},
            "created_at": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")}


class Planting(unittest.TestCase):
    def test_one_added_line_outside_the_tests_is_changed_and_said(self):
        for seed in range(12):
            planted_diff, planted = defects.plant(DIFF, seed)
            before, after = DIFF.split("\n"), planted_diff.split("\n")
            changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
            self.assertEqual(len(before), len(after))
            self.assertEqual(len(changed), 1, seed)
            self.assertEqual(planted["file"], "src/parse.py", "never in a test file")
            self.assertEqual(after[changed[0]], "+" + planted["after"])
            self.assertEqual(before[changed[0]], "+" + planted["before"])
            self.assertIn(planted["kind"], defects.KINDS)
            # The line number in the new file: the hunk starts at 10, one context line first.
            self.assertEqual(planted["line"], 10 + changed[0] - 2)

    def test_the_same_seed_plants_the_same_defect_and_the_kinds_vary(self):
        self.assertEqual(defects.plant(DIFF, 5), defects.plant(DIFF, 5))
        kinds = {defects.plant(DIFF, seed)[1]["kind"] for seed in range(30)}
        self.assertGreaterEqual(len(kinds), 3, kinds)

    def test_the_kinds_say_what_they_do(self):
        cases = {"inverted_condition": ("    if not text:", "    if not (not text):"),
                 "swallowed_error": ("        raise ValueError(\"empty\")", "        pass"),
                 "dropped_result": ("    return rows", "    return None"),
                 "flipped_comparison": ("    ok = a == b", "    ok = a != b"),
                 "off_by_one": ("    while i < n:", "    while i <= n:"),
                 "flipped_flag": ("    done = True", "    done = False")}
        for kind, (before, after) in cases.items():
            self.assertEqual(defects.KINDS[kind][2](before), after, kind)

    def test_nothing_to_plant_in_is_none(self):
        self.assertIsNone(defects.plant("diff --git a/README.md b/README.md\n@@ -1 +1,2 @@\n # x\n+Some words.\n", 1))
        self.assertIsNone(defects.plant("", 1))


class Judging(unittest.TestCase):
    planted = {"kind": "swallowed_error", "file": "src/parse.py", "line": 12, "after": "        pass"}

    def test_caught_flagged_missed_and_no_verdict(self):
        self.assertEqual(defects.judge("request_changes", ["[new] `src/parse.py:12` ignores an empty input."], self.planted), "caught")
        self.assertEqual(defects.judge("request_changes", ["The README is out of date."], self.planted), "flagged")
        self.assertEqual(defects.judge("approve", [], self.planted), "missed")
        self.assertEqual(defects.judge("unavailable", [], self.planted), "unavailable")

    def test_a_quote_of_the_planted_line_counts(self):
        planted = {"kind": "inverted_condition", "file": "src/parse.py", "line": 11, "after": "    if not (not text):"}
        self.assertEqual(defects.judge("request_changes", ["The guard `if not (not text):` is inverted."], planted), "caught")


class TheLedger(unittest.TestCase):
    def test_lines_round_trip_once_a_day_and_only_the_jobs(self):
        comments = [line(), line(status="missed"), line(reviewer="second", status="missed"), line(user="mallory"),
                    {"body": "<!-- agent-defect case=app#7 kind=nope reviewer=gate status=caught run=1 -->\n```json\n{}\n```",
                     "user": {"login": ACTIONS_BOT}, "created_at": "2026-11-26T00:00:00Z"}]
        found = defects.lines(comments, ACTIONS_BOT)
        self.assertEqual([(f["reviewer"], f["status"]) for f in found], [("gate", "caught"), ("second", "missed")])
        self.assertEqual((found[0]["file"], found[0]["line"], found[0]["after"]), ("src/parse.py", 12, "        pass"))

    def test_a_bad_record_is_refused(self):
        with self.assertRaises(ValueError):
            defects.comment("app#7", {"kind": "made_up", "file": "x"}, "gate", "caught", 1)
        with self.assertRaises(ValueError):
            defects.comment("app 7", {"kind": "swallowed_error", "file": "x"}, "gate", "caught", 1)

    def test_miss_rate_and_the_list(self):
        ledger = defects.lines([line(case="app#1", status="caught", days_ago=1), line(case="app#2", status="flagged", days_ago=2),
                                line(case="app#3", status="missed", days_ago=3), line(case="app#4", status="unavailable", days_ago=4),
                                line(case="app#1", reviewer="second", status="caught", days_ago=1),
                                line(case="app#9", status="missed", days_ago=40)], ACTIONS_BOT)
        rates = defects.summary(ledger, NOW)
        self.assertEqual(rates["gate"], {"planted": 4, "caught": 1, "flagged": 1, "missed": 1, "unavailable": 1, "miss_rate": 0.67})
        self.assertEqual(rates["second"]["miss_rate"], 0.0)
        text = defects.render(ledger, NOW)
        self.assertIn("Planted defects, the last 28 days (4):", text)
        self.assertIn("app#1 src/parse.py:12 swallowed error: `pass` -> gate: caught; second: caught", text)
        self.assertIn("app#3 src/parse.py:12 swallowed error: `pass` -> gate: missed (approved)", text)
        self.assertIn("- gate: 67% (1 caught, 1 flagged for something else, 1 missed, 1 no verdict, of 4)", text)
        self.assertNotIn("app#9", text, "older than the window")
        self.assertIn("No planted defects", defects.render([], NOW))


def case(n, set_="regression"):
    return {"id": f"app#{n}", "repo": "app", "issue": n, "pr": 100 + n, "set": set_, "merged_sha": "a" * 40, "base": "b" * 40,
            "first_sha": "c" * 40, "first_base": "d" * 40, "second": "", "merged_at": "2026-11-20"}


class Due(unittest.TestCase):
    def test_once_a_day_regression_cases_not_planted_lately(self):
        cases = [case(1), case(2, "capability"), case(3), case(4), case(5)]
        recent = defects.lines([line(case="app#3", days_ago=2)], ACTIONS_BOT)
        self.assertEqual([c["id"] for c in defects.due(cases, recent, NOW, most=2)], ["app#1", "app#4"])
        today = defects.lines([line(case="app#3", days_ago=0)], ACTIONS_BOT)
        self.assertEqual(defects.due(cases, today, NOW), [], "today's are planted already")

    def test_inputs_carry_the_planted_change(self):
        shown = {"title": "t", "body": "b", "diff": DIFF, "changed": ["src/parse.py", "tests/test_parse.py"]}
        with mock.patch.object(replay, "read_cases", lambda *a, **k: [case(1), case(2)]), \
                mock.patch.object(replay, "materials", lambda gh, org, c: None if c["id"] == "app#1" else shown):
            (item,) = replay.defect_inputs(fx.cfg(), None, None, NOW, [])
        self.assertEqual(item["id"], "app#2", "a case GitHub cannot give is skipped")
        self.assertNotEqual(item["shown"]["diff"], DIFF)
        self.assertEqual(item["planted"]["file"], "src/parse.py")
        self.assertIn("+" + item["planted"]["after"], item["shown"]["diff"].split("\n"))


class Scoring(unittest.TestCase):
    def item(self):
        found = defects.plant(DIFF, 1)
        return {**case(1), "shown": {"title": "t", "body": "b", "diff": found[0], "changed": ["src/parse.py"]}, "planted": found[1]}

    def test_each_reviewer_the_business_has_is_asked(self):
        asked = []

        def ask(cfg, c, shown, reviewer, key):
            asked.append(reviewer)
            return ("request_changes", [f"`{c['planted']['file']}` is wrong"]) if reviewer == "gate" else ("approve", [])
        only_gate = replay.score_defects(dataclasses.replace(fx.cfg(), review_second_models=()), [self.item()], "k", ask=ask)
        self.assertEqual([(r["reviewer"], r["status"]) for r in only_gate], [("gate", "caught")])
        both = replay.score_defects(dataclasses.replace(fx.cfg(), review_second_models=("other",)), [self.item(), {"bad": 1}], "k", ask=ask)
        self.assertEqual([(r["reviewer"], r["status"]) for r in both], [("gate", "caught"), ("second", "missed")])
        self.assertEqual(asked, ["gate", "gate", "second"])

    def test_the_job_step_scores_planted_defects_and_says_so(self):
        with tempfile.TemporaryDirectory() as area:
            with open(os.path.join(area, "_experiments.json"), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "experiments": [], "measures": []}, handle)
            with open(os.path.join(area, defects.FILE), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "defects": [self.item()]}, handle)
            rows = [{"case": "app#1", "planted": self.item()["planted"], "reviewer": "gate", "status": "missed"}]
            with mock.patch.object(replay, "score_defects", lambda cfg, items, key, more: rows), contextlib.redirect_stdout(io.StringIO()):
                result, answer = schedule_steps.run_experiments(fx.cfg(), area, "k", 30)
            self.assertTrue(result["ok"])
            self.assertFalse(result.get("skipped"))
            self.assertEqual(result["defects"], rows)
            self.assertIn("## Planted defects", answer)
            self.assertIn("app#1", answer)
            with open(os.path.join(area, defects.FILE), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "defects": []}, handle)
            with mock.patch.object(replay, "score_defects", lambda cfg, items, key, more: []), contextlib.redirect_stdout(io.StringIO()):
                result, _ = schedule_steps.run_experiments(fx.cfg(), area, "k", 30)
            self.assertTrue(result["skipped"], "nothing to score: no digest")


class TheFileStep(unittest.TestCase):
    def test_one_line_per_defect_and_reviewer_and_a_bad_record_is_refused(self):
        gh = FakeGitHub()
        gh.add_repo(CONTROL)
        planted = defects.plant(DIFF, 1)[1]
        said = schedule_steps.file_defects(fx.cfg(), gh, [{"case": "app#1", "planted": planted, "reviewer": "gate", "status": "caught"},
                                                          {"case": "app#1", "planted": planted, "reviewer": "judge", "status": "caught"},
                                                          {"case": "app#1", "planted": {**planted, "kind": "x"}, "reviewer": "gate", "status": "caught"}],
                                           4_000_001, NOW)
        self.assertEqual(said[0], "Planted defect in app#1: gate caught.")
        self.assertTrue(all(s.startswith("::warning::") for s in said[1:]), said)
        (comment,) = [e for e in gh.log if e[0] == "comment"]
        found = defects.lines([{"body": comment[3], "user": {"login": ACTIONS_BOT}, "created_at": "2026-11-27T19:00:00Z"}], ACTIONS_BOT)
        self.assertEqual([(f["case"], f["reviewer"], f["status"]) for f in found], [("app#1", "gate", "caught")])


class TheCommand(unittest.TestCase):
    def run_check(self, comments, *args):
        out = io.StringIO()
        with mock.patch.object(defects_cli.config, "load", fx.cfg), mock.patch.object(defects_cli.runtime, "now", lambda: NOW), \
                mock.patch.object(defects_cli.runtime, "github_from_env", lambda name: None), \
                mock.patch.object(defects_cli.runtime, "ledger_comments", lambda *a, **k: comments), contextlib.redirect_stdout(out):
            code = defects_cli.main(["check", *args])
        return code, out.getvalue()

    def test_check_prints_each_planted_defect_with_its_status(self):
        code, text = self.run_check([line(case="app#1"), line(case="app#2", status="missed", days_ago=2)])
        self.assertEqual(code, 0)
        self.assertIn("app#1 src/parse.py:12 swallowed error: `pass` -> gate: caught", text)
        self.assertIn("app#2 src/parse.py:12 swallowed error: `pass` -> gate: missed (approved)", text)
        self.assertIn("- gate: 50%", text)
        code, text = self.run_check([line(case="app#1")], "--json")
        data = json.loads(text)
        self.assertEqual((data["defects"][0]["case"], data["defects"][0]["status"]), ("app#1", "caught"))
        self.assertEqual(data["reviewers"]["gate"]["caught"], 1)

    def test_nothing_planted_yet_says_so(self):
        code, text = self.run_check([])
        self.assertEqual(code, 1)
        self.assertIn("No planted defects", text)

    def test_plant_by_hand(self):
        with tempfile.NamedTemporaryFile("w", suffix=".diff", delete=False) as handle:
            handle.write(DIFF)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(defects_cli.main(["plant", "--diff", handle.name, "--seed", "x"]), 0)
            self.assertIn('"file": "src/parse.py"', out.getvalue())
        finally:
            os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
