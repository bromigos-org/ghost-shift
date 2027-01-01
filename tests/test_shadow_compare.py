import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.agentlib.ledgerdirect import direct_key

ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / "scripts/shadow_compare.py"
STAMP = "2026-12-15T09:00:00Z"


class ShadowCompareTests(unittest.TestCase):
    def run_comparator(self, tick, controller, github, store):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for name, data in zip(("tick", "controller", "github", "store"),
                                  (tick, controller, github, store)):
                path = Path(folder) / f"{name}.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                paths.append(path)
            result = subprocess.run([sys.executable, str(COMMAND), *paths], cwd=ROOT,
                                    capture_output=True, text=True)
        return result

    def report(self, tick, controller, github, store):
        result = self.run_comparator(tick, controller, github, store)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_scheduling_compares_decision_identities(self):
        # The cycle-plan wrapper is written by scripts/cycle_plan.py (keep).
        # Schedule actions are keyed by id in scripts/controller.py (decision_key).
        shared = {"type": "schedule", "id": "shared-job"}
        tick = {"schema": 1, "plan": {"actions": [shared, {"type": "schedule", "id": "cron-job"}]}}
        controller = {"actions": [{"type": "schedule", "id": "controller-job"}, shared]}
        report = self.report(tick, controller, {}, {"schema": 2, "ledgers": {}})
        self.assertEqual(report["scheduling"], {
            "matches": 1,
            "only_cron": ["schedule:cron-job"],
            "only_controller": ["schedule:controller-job"],
            "missing_plans": [],
        })

    def test_scheduling_distinguishes_missing_plan_from_empty_plan(self):
        report = self.report(None, {"actions": []}, {}, {"schema": 2, "ledgers": {}})
        self.assertEqual(report["scheduling"], {"missing_plans": ["cron"]})
        report = self.report({"schema": 1, "plan": {"actions": []}}, {"actions": []},
                             {}, {"schema": 2, "ledgers": {}})
        self.assertEqual(report["scheduling"]["matches"], 0)
        self.assertEqual(report["scheduling"]["missing_plans"], [])

    def test_scheduling_rejects_malformed_plan(self):
        result = self.run_comparator(None, {"actions": [{}]}, {}, {"schema": 2, "ledgers": {}})
        self.assertEqual(result.returncode, 2)
        self.assertIn("controller", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_ledgers_report_matches_different_bodies_and_missing_twins(self):
        # GitHub comments enter through ledgerstore.mirror_lines. A store
        # fetch uses ledgerread._bad_line and folds twins with ledgersource.folded.
        comments = [
            {"id": cid, "created_at": STAMP, "user": {"login": author}, "body": body}
            for cid, author, body in (
                (11, "github-actions[bot]", "one  \n"),
                (12, "github-actions[bot]", "two"),
                (13, "github-actions[bot]", "three"),
                (15, "someone", "human comment"),
            )
        ]
        mirrored = {"key": "gh-11", "comment_id": 11, "body": "one",
                    "author": "github-actions[bot]", "month": "2026-12", "at": STAMP}
        direct = [
            {"key": direct_key(cid), "comment_id": 10**15 + cid,
             "month": "2026-12", "at": STAMP, "author": "github-actions[bot]", **body}
            for cid, body in ((11, {"same_as": 11}), (12, {"body": "changed"}), (14, {"body": "four"}))
        ]
        mirrored_only = dict(mirrored, key="gh-13", comment_id=13, body="three")
        store = {"schema": 2, "ledgers": {"reviews": {"lines": [mirrored, mirrored_only, *direct]}}}
        result = self.report(None, None, {"reviews": comments, "accounts": []}, store)
        self.assertEqual(result["ledgers"]["reviews"], {
            "matches": 1,
            "different_text": [12],
            "missing_in_store": [13],
            "missing_in_github": [direct_key(14)],
        })
        self.assertEqual(result["ledgers"]["accounts"], {"missing_sources": ["store"]})
        self.assertNotIn("changed", json.dumps(result))

    def test_ledgers_reject_duplicate_direct_lines(self):
        row = {"key": direct_key(11), "comment_id": 10**15 + 11,
               "month": "2026-12", "at": STAMP, "body": "one"}
        store = {"schema": 2, "ledgers": {"reviews": {"lines": [row, row]}}}
        result = self.run_comparator(None, None, {"reviews": []}, store)
        self.assertEqual(result.returncode, 2)
        self.assertIn("given twice", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_ledgers_treat_incomplete_slice_as_unavailable(self):
        store = {"schema": 2, "ledgers": {"reviews": {"lines": [], "left": {"demo/repo#1": []}}}}
        report = self.report(None, None, {"reviews": []}, store)
        self.assertEqual(report["ledgers"]["reviews"], {"missing_sources": ["store"]})
