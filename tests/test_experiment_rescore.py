"""Re-scoring the last month's kept experiments under the paired test
(scripts/experiment_rescore.py). The ledger lines are written
by the ledger's own writer (experiments.comment) and read by its own reader
(experiments.lines), as the job writes and the planner reads them.

    python3 -m unittest discover -s tests -p test_experiment_rescore.py
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import experiments  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402
import experiment_rescore  # noqa: E402

NOW = "2026-12-24T00:00:00Z"


def score(right, answered):
    return {"cases": answered, "answered": answered, "right": right, "second": 0, "second_agreed": 0}


def entry(issue, outcome, at, numbers, version="0123456789abcdef", login=ACTIONS_BOT, updated=None):
    body = experiments.comment("agents", issue, version, outcome, 51000000000 + issue, numbers)
    return {"user": {"login": login}, "body": body, "created_at": at, "updated_at": updated or at}


def numbers(today, change, cases, four=None):
    out = {"set": "capability", "target": "prompts/review.md", "cases": cases, "today": score(today, cases), "change": score(change, cases)}
    if four is not None:
        out["four"] = four
    return out


LEDGER = [
    # Kept by today's rule on 2 more right; only 3 cases differ.
    entry(101, "kept", "2026-12-22T09:20:00Z", numbers(4, 6, 8, {"both": 3, "today": 0, "change": 3, "neither": 2}) | {"set": "all"}),
    # Kept with 7 of 7 differing cases in its favour.
    entry(102, "kept", "2026-12-23T15:20:00Z", numbers(1, 8, 8, {"both": 1, "today": 0, "change": 7, "neither": 0})),
    # Written before the ledger carried paired counts: 2 more right of 8.
    entry(103, "kept", "2026-12-10T09:20:00Z", numbers(3, 5, 8)),
    # Dropped: not a kept experiment, not listed.
    entry(104, "dropped", "2026-12-20T09:20:00Z", numbers(5, 4, 8, {"both": 4, "today": 1, "change": 0, "neither": 3})),
    # Kept, but more than a month ago.
    entry(105, "kept", "2026-11-01T09:20:00Z", numbers(0, 8, 8, {"both": 0, "today": 0, "change": 8, "neither": 0})),
    # Edited after it was written: the ledger's reader does not trust it.
    entry(106, "kept", "2026-12-21T09:20:00Z", numbers(0, 8, 8, {"both": 0, "today": 0, "change": 8, "neither": 0}), updated="2026-12-21T10:00:00Z"),
    # Not written by the job.
    entry(107, "kept", "2026-12-21T09:20:00Z", numbers(0, 8, 8, {"both": 0, "today": 0, "change": 8, "neither": 0}), login="someone"),
]


class Rescore(unittest.TestCase):
    def run_cli(self, ledger, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "comments.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(ledger, handle)
            out = io.StringIO()
            with redirect_stdout(out):
                code = experiment_rescore.main(["--comments", path, "--now", NOW, *extra])
        return code, out.getvalue()

    def test_lists_which_kept_experiments_would_still_be_kept(self):
        code, text = self.run_cli(LEDGER, "--json")
        self.assertEqual(code, 0)
        found = {row["issue"]: row for row in json.loads(text)["experiments"]}
        self.assertEqual(sorted(found), [101, 102, 103])
        self.assertEqual((found[102]["outcome"], found[102]["differing"]), ("keep", 7))
        self.assertAlmostEqual(found[102]["p"], 1 / 128)
        self.assertEqual(found[103]["basis"], "scores")
        self.assertEqual(found[103]["outcome"], "drop")

    def test_fewer_than_six_differing_cases_would_be_dropped(self):
        code, text = self.run_cli(LEDGER)
        self.assertEqual(code, 0)
        line = next(l for l in text.splitlines() if l.startswith("- control#101 "))
        self.assertIn("would be dropped: 3 differing, p = 0.1250", line)
        self.assertIn("fewer than 6", line)
        self.assertIn("1 would still be kept, 2 would be dropped, 0 can't tell.", text)
        self.assertIn("- control#102 ", text)
        self.assertIn("still kept: 7 differing, p = 0.0078", text)

    def test_nothing_kept_exits_one(self):
        code, text = self.run_cli([LEDGER[3]])
        self.assertEqual(code, 1)
        self.assertIn("No experiment was kept in the last 31 days.", text)

    def test_the_window_is_the_days_asked(self):
        code, text = self.run_cli(LEDGER, "--days", "62", "--json")
        self.assertEqual(code, 0)
        self.assertIn(105, [row["issue"] for row in json.loads(text)["experiments"]])


if __name__ == "__main__":
    unittest.main()
