"""The first pass's pilot bar (ticket 1655; agentlib/firstpasspilot.py): no
send-back returns a change to its writer until a report shows zero false
rejections on at least 100 distinct known-good changes and at least 80%
caught in each defect class on at least 20 distinct changes per class;
repeated runs of one change count once."""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import firstpasspilot as pilot

ORG, MODEL = "acme", "lab-model"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def passing_report(org: str, model: str) -> dict:
    """The smallest report that passes: exactly MIN_GOOD good changes (first
    in the list) and MIN_PER_CLASS of each defect class, all answered right."""
    results = [{"id": f"good#{n}", "kind": "good", "fault": "", "sent_back": False, "diff_sha256": _sha(f"good {n}")}
               for n in range(pilot.MIN_GOOD)]
    for cls in pilot.CATEGORIES:
        results += [{"id": f"{cls}#{n}", "kind": "broken", "class": cls, "sent_back": True, "diff_sha256": _sha(f"{cls} {n}")}
                    for n in range(pilot.MIN_PER_CLASS)]
    return {"org": org, "model": model, "results": results}


class Bar(unittest.TestCase):
    def test_the_smallest_passing_report_passes(self):
        result = pilot.score(passing_report(ORG, MODEL), ORG, MODEL)
        self.assertTrue(result["passes"], result["problems"])
        self.assertEqual((result["good"], result["false_rejections"]), (100, 0))
        self.assertEqual(result["classes"]["secret"], {"changes": 20, "caught": 20})

    def test_one_false_rejection_fails(self):
        report = passing_report(ORG, MODEL)
        report["results"][5]["sent_back"] = True
        result = pilot.score(report, ORG, MODEL)
        self.assertFalse(result["passes"])
        self.assertIn("1 known-good change(s) sent back", result["problems"])

    def test_too_few_good_changes_fail(self):
        report = passing_report(ORG, MODEL)
        report["results"].pop(0)
        self.assertIn("99 distinct known-good changes, fewer than 100", pilot.score(report, ORG, MODEL)["problems"])

    def test_repeats_of_one_change_count_once(self):
        report = passing_report(ORG, MODEL)
        report["results"][0:pilot.MIN_GOOD] = [dict(report["results"][0], id=f"good#{n}") for n in range(pilot.MIN_GOOD)]
        result = pilot.score(report, ORG, MODEL)
        self.assertEqual(result["good"], 1)
        self.assertFalse(result["passes"])

    def test_each_defect_class_needs_twenty_and_eighty_percent(self):
        report = passing_report(ORG, MODEL)
        caught = [r for r in report["results"] if r.get("class") == "broken_code"]
        for r in caught[:4]:
            r["sent_back"] = False  # 16 of 20: exactly 80%, still passes
        self.assertTrue(pilot.score(report, ORG, MODEL)["passes"])
        caught[4]["sent_back"] = False  # 15 of 20
        self.assertIn("broken_code: 15 of 20 sent back, under 80%", pilot.score(report, ORG, MODEL)["problems"])
        report = passing_report(ORG, MODEL)
        report["results"] = [r for r in report["results"] if r.get("class") != "secret"]
        self.assertIn("secret: 0 distinct changes, fewer than 20", pilot.score(report, ORG, MODEL)["problems"])

    def test_a_defect_asked_twice_is_caught_only_if_both_runs_caught_it(self):
        report = passing_report(ORG, MODEL)
        first = next(r for r in report["results"] if r.get("class") == "tests_weakened")
        report["results"].append(dict(first, sent_back=False))
        self.assertEqual(pilot.score(report, ORG, MODEL)["classes"]["tests_weakened"], {"changes": 20, "caught": 19})

    def test_a_good_change_sent_back_on_any_run_is_a_false_rejection(self):
        report = passing_report(ORG, MODEL)
        report["results"].append(dict(report["results"][3], sent_back=True))
        self.assertEqual(pilot.score(report, ORG, MODEL)["false_rejections"], 1)

    def test_the_replays_planted_faults_name_their_class(self):
        report = passing_report(ORG, MODEL)
        for r in report["results"]:
            if r.get("class") == "tests_weakened":
                del r["class"]
                r["fault"] = "skip_test"
        self.assertTrue(pilot.score(report, ORG, MODEL)["passes"])

    def test_unanswered_unsigned_or_unclassed_results_count_for_nothing(self):
        report = passing_report(ORG, MODEL)
        for broken in ({"error": "no usable answer"}, {"diff_sha256": ""}, {"diff_sha256": "abc"}, {"sent_back": "yes"},
                       {"kind": "broken", "class": "style", "fault": ""}):
            with self.subTest(broken=broken):
                changed = copy.deepcopy(report)
                changed["results"][0].update(broken)
                self.assertFalse(pilot.score(changed, ORG, MODEL)["passes"])

    def test_one_change_cannot_be_both_good_and_defective(self):
        report = passing_report(ORG, MODEL)
        report["results"].append(dict(report["results"][-1], kind="good", sent_back=False))
        self.assertFalse(pilot.score(report, ORG, MODEL)["passes"])

    def test_another_company_or_model_does_not_count(self):
        self.assertFalse(pilot.score(passing_report("other", MODEL), ORG, MODEL)["passes"])
        self.assertFalse(pilot.score(passing_report(ORG, "big-model"), ORG, MODEL)["passes"])
        self.assertFalse(pilot.score(passing_report(ORG, MODEL), ORG, "")["passes"])
        self.assertFalse(pilot.score([], ORG, MODEL)["passes"])

    def test_the_first_replay_is_far_below_the_bar(self):
        # data/first-pass-replay-2026-12-06.json: 20 good and 10 broken, no diff hashes.
        path = Path(__file__).resolve().parents[1] / "data" / "first-pass-replay-2026-12-06.json"
        if not path.exists():
            self.skipTest("this business's own data (a copy for another business drops it)")
        report = dict(json.loads(path.read_text(encoding="utf-8")), org=ORG, model=MODEL)
        self.assertFalse(pilot.score(report, ORG, MODEL)["passes"])


class Ready(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "first-pass-pilot.json"
        self.enterContext(mock.patch.object(pilot, "REPORT_PATH", self.path))

    def test_no_report_is_shadow(self):
        self.assertFalse(pilot.ready(ORG, MODEL))

    def test_a_passing_report_is_ready(self):
        self.path.write_text(json.dumps(passing_report(ORG, MODEL)), encoding="utf-8")
        self.assertTrue(pilot.ready(ORG, MODEL))
        self.assertFalse(pilot.ready(ORG, "another-model"))

    def test_an_unreadable_report_is_shadow(self):
        for text in ("{", "[]", "null", json.dumps({"org": ORG, "model": MODEL, "results": [1, "x", None]})):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                self.assertFalse(pilot.ready(ORG, MODEL))


class Where(unittest.TestCase):
    def test_the_report_lives_in_the_repositorys_data(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(pilot.REPORT_PATH, root / "data" / "first-pass-pilot.json")


if __name__ == "__main__":
    unittest.main()
