import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from question_budget import QuestionBudget


class QuestionBudgetTests(unittest.TestCase):
    def test_skips_earlier_answers(self):
        budget = QuestionBudget(2)
        self.assertEqual(budget.select(["format"], answered=["format"]), [])
        self.assertEqual(budget.select(["format", "audience", "deadline"]),
                         ["audience", "deadline"])

    def test_caps_across_batches(self):
        for cap in (1, 2, 3):
            with self.subTest(cap=cap):
                budget = QuestionBudget(cap)
                self.assertEqual(budget.select(["audience"]), ["audience"])
                self.assertEqual(budget.select(["format", "deadline", "scope"]),
                                 ["format", "deadline"][:cap - 1])
                self.assertEqual(budget.select(["location"]), [])

    def test_duplicate_leaves_room_for_later_question(self):
        budget = QuestionBudget(2)
        self.assertEqual(budget.select(["format", "format"]), ["format"])
        self.assertEqual(budget.select(["format", "audience"]), ["audience"])
        self.assertEqual(budget.select(["deadline"]), [])

    def test_keeps_jobs_separate(self):
        first_job = QuestionBudget(1)
        second_job = QuestionBudget(1)
        self.assertEqual(first_job.select(["format"], answered=["audience"]),
                         ["format"])
        self.assertEqual(first_job.select(["deadline"]), [])
        self.assertEqual(second_job.select(["audience", "format"]), ["audience"])

    def test_rejects_invalid_caps(self):
        for cap in (0, 4, -1, True, 2.0, "2"):
            with self.subTest(cap=cap):
                with self.assertRaises(ValueError):
                    QuestionBudget(cap)
