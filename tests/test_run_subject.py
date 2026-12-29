"""A run's subject (docs/plane.md, "Starting from the item"; architecture 9.7,
P4b 3c-1): a run line may name the work's Plane item, `subject=plane:<REF>`,
beside or instead of (issue 0) its issue; every reader takes a line with or
without it; the work's branch is then `agent/<REF>`. Nothing writes one yet.

Run: python3 -m unittest discover -s tests -p test_run_subject.py
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import markers, planeitem  # noqa: E402

BOT = "github-actions[bot]"
AT = "2026-12-12T10:00:00Z"


def entries(*bodies):
    return markers.run_entries([{"user": {"login": BOT}, "body": body, "created_at": AT} for body in bodies], BOT)


class RunLine(unittest.TestCase):
    def test_a_subject_is_written_last_and_read_back(self):
        line = markers.run_marker("start", "app", 7, "20261212T100000Z", mode="new", task="a" * 32, run=42, subject="plane:ACME-12")
        self.assertTrue(line.endswith(" subject=plane:ACME-12 -->"), line)
        (entry,) = entries(line)
        self.assertEqual((entry["repo"], entry["issue"], entry["subject"]), ("app", 7, "plane:ACME-12"))
        self.assertEqual(markers.work_key(entry), ("app", 7), "with an issue, keyed by it as every reader is today")

    def test_a_line_with_no_issue_is_keyed_by_its_subject(self):
        (entry,) = entries(markers.run_marker("start", "app", 0, "20261212T100000Z", run=42, subject="plane:ACME-12"))
        self.assertEqual(markers.work_key(entry), ("subject", "plane:ACME-12"))
        (entry,) = entries(markers.run_marker("start", "app", 0, "20261212T100000Z", run=42))
        self.assertEqual(markers.work_key(entry), ("app", 0))

    def test_every_line_from_before_reads_as_before(self):
        line = markers.run_marker("start", "app", 7, "20261212T100000Z", mode="new", task="a" * 32, run=42, rule="lab_default", pick="default")
        (entry,) = entries(line)
        self.assertEqual(entry["subject"], "")
        self.assertEqual(markers.work_key(entry), ("app", 7))

    def test_a_subject_out_of_shape(self):
        for bad in ("plane:acme-12", "linear:ACME-12", "plane:ACME-0", "ACME-12"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                markers.run_marker("start", "app", 7, "0", subject=bad)
        (entry,) = entries("<!-- agent-run kind=start repo=app issue=7 epoch=0 run=42 subject=plane:acme-12 -->")
        self.assertEqual(entry["subject"], "", "read as none, never guessed")


class Branch(unittest.TestCase):
    def test_the_subject_s_branch(self):
        self.assertEqual(markers.branch_for_subject("plane:ACME-12"), "agent/ACME-12")
        self.assertEqual(markers.branch_for_subject("plane:ACME-12"), planeitem.branch({"ref": "ACME-12"}))
        self.assertEqual(markers.subject_from_branch("agent/ACME-12"), "plane:ACME-12")
        for ref in ("agent/issue-7", "agent/acme-12", "agent/ACME-12/x", "main"):
            with self.subTest(ref=ref):
                self.assertEqual(markers.subject_from_branch(ref), "")
        self.assertIsNone(markers.issue_from_branch("agent/ACME-12"), "an issue branch stays an issue branch")
        with self.assertRaises(ValueError):
            markers.branch_for_subject("ACME-12")


if __name__ == "__main__":
    unittest.main()
