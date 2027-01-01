"""The replay suite's `outcome` set (ticket 2310; agentlib/replaycases.py
`outcome_cases`, scripts/replay.py `outcome_inputs`/`score_outcomes`, the
experiments job): merged changes a later change reverted within 14 days,
checked in by hand, replayed as they merged; the report says how many
today's gate sends back."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx

from agentlib import controlpaths, experiments, replaycases
from agentlib.github import GitHubError, RateLimited

import replay
import schedule as schedule_steps

ROOT = Path(__file__).resolve().parents[1]


def row(**over) -> dict:
    return {"repo": "app", "pr": 30, "merged_sha": "a" * 40, "base": "b" * 40, "merged_at": "2026-12-01", "reverted_by": 31,
            "reverted_at": "2026-12-03", "how": "revert", "why": "It broke the parser.", **over}


def data(*rows, org="acme") -> dict:
    return {"org": org, "cases": list(rows)}


class Cases(unittest.TestCase):
    def test_a_reverted_merge_is_a_case_replayed_as_it_merged(self):
        (case,) = replaycases.outcome_cases(data(row(issue=7)), "acme")
        self.assertEqual((case["id"], case["issue"], case["set"], case["reverted_by"]), ("app#30", 7, "outcome", 31))
        self.assertEqual(replaycases.expected(case), ("b" * 40, "a" * 40, "request_changes"))
        self.assertEqual(replaycases.outcome_cases(data(row()), "acme")[0]["issue"], 30, "no issue: the pull request's own")

    def test_only_whole_cases_reverted_within_fourteen_days(self):
        for bad in (row(reverted_at="2026-12-16"), row(reverted_at="2026-11-30"), row(merged_sha="abc"), row(base=""), row(why=" "),
                    row(pr="30"), row(reverted_by=None), row(merged_at="yesterday"), "x"):
            with self.subTest(bad=bad):
                self.assertEqual(replaycases.outcome_cases(data(bad), "acme"), [])
        self.assertEqual(len(replaycases.outcome_cases(data(row(reverted_at="2026-12-15")), "acme")), 1, "14 days is still in")

    def test_another_companys_file_counts_for_nothing(self):
        self.assertEqual(replaycases.outcome_cases(data(row(), org="other"), "acme"), [])
        self.assertEqual(replaycases.outcome_cases([], "acme"), [])

    def test_the_checked_in_cases(self):
        path = ROOT / replaycases.OUTCOME_FILE
        if not path.exists():
            self.skipTest("this business's own data (a copy for another business drops it)")
        found = replaycases.outcome_cases(json.loads(path.read_text(encoding="utf-8")), "bromigos-org")
        self.assertGreaterEqual(len(found), 3, "at least three verified reverts")
        self.assertEqual(len({c["id"] for c in found}), len(found))

    def test_the_cases_are_where_ghosts_cannot_write_them(self):
        self.assertTrue(controlpaths.control_closed(replaycases.OUTCOME_FILE))


class Scoring(unittest.TestCase):
    CASES = replaycases.outcome_cases(data(row(), row(pr=40), row(pr=50)), "acme")

    def test_how_many_are_sent_back(self):
        scored = replaycases.score_outcomes(self.CASES, {"app#30": "request_changes", "app#40": "approve", "app#50": "unavailable"})
        self.assertEqual(scored, {"cases": 3, "answered": 2, "caught": 1, "missed": ["app#40"], "unavailable": ["app#50"]})
        self.assertEqual(replaycases.outcome_line(scored), "Today's reviewer sends back 1 of 2 merged change(s) that were later reverted "
                                                           "(1 more could not be asked: app#50); it would approve app#40.")
        everything = replaycases.score_outcomes(self.CASES, dict.fromkeys(("app#30", "app#40", "app#50"), "request_changes"))
        self.assertEqual(replaycases.outcome_line(everything), "Today's reviewer sends back 3 of 3 merged change(s) that were later reverted.")

    def test_other_sets_are_not_counted(self):
        self.assertEqual(replaycases.score_outcomes([{"id": "app#1", "set": "capability"}], {"app#1": "request_changes"})["cases"], 0)


class TheCommand(unittest.TestCase):
    def gh(self):
        gh = mock.Mock()
        gh.issue.return_value = {"title": "Fix it", "body": "Done when it works."}
        gh.get.return_value = {"files": [{"filename": "src/a.py", "patch": "@@ -1 +1 @@\n-x\n+y"}]}
        return gh

    def test_inputs_carry_the_change_as_it_merged(self):
        with tempfile.TemporaryDirectory() as area:
            path = os.path.join(area, "outcome-cases.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data(row(), org=fx.cfg().org), handle)
            gh = self.gh()
            (item,) = replay.outcome_inputs(fx.cfg(), gh, path)
            gh.get.assert_called_once_with(f"repos/{fx.cfg().org}/app/compare/{'b' * 40}...{'a' * 40}")
            self.assertEqual(item["shown"]["changed"], ["src/a.py"])
            self.assertEqual(replay.outcome_inputs(fx.cfg(), gh, os.path.join(area, "missing.json")), [])

    def test_each_case_is_asked_of_todays_gate(self):
        items = [{**c, "shown": {"title": "", "body": "", "diff": "", "changed": []}} for c in Scoring.CASES]
        asked = []

        def ask(cfg, case, found, template, key):
            asked.append((case["id"], template))
            return "approve" if case["id"] == "app#40" else "request_changes"
        scored = replay.score_outcomes(fx.cfg(), items + [{"id": "x"}], "k", ask=ask, template="today")
        self.assertEqual(asked, [("app#30", "today"), ("app#40", "today"), ("app#50", "today")])
        self.assertEqual((scored["caught"], scored["answered"], scored["missed"]), (2, 3, ["app#40"]))
        self.assertIn("sends back 2 of 3", scored["line"])


class TheJob(unittest.TestCase):
    def run_job(self, outcomes, experiments_=(), unread="", defects_=()):
        with tempfile.TemporaryDirectory() as area:
            with open(os.path.join(area, experiments.FILE), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "experiments": list(experiments_), "measures": [], "outcomes": outcomes, "unread": unread}, handle)
            card = {"repo": "control", "issue": 9, "version": "v", "outcome": "kept", "why": "better", "numbers": {}, "card": "- #9 kept"}
            scored = {"cases": 3, "answered": 3, "caught": 2, "missed": ["app#40"], "unavailable": [], "verdicts": {"app#30": "request_changes"},
                      "line": "Today's reviewer sends back 2 of 3 merged change(s) that were later reverted; it would approve app#40."}
            with mock.patch.object(replay, "score_experiment", lambda cfg, item, key, more, heard: card), \
                    mock.patch.object(replay, "score_outcomes", lambda cfg, items, key, more: scored), \
                    mock.patch.object(replay, "score_defects", lambda cfg, items, key, more: list(defects_)), contextlib.redirect_stdout(io.StringIO()):
                return schedule_steps.run_experiments(fx.cfg(), area, "k", 30)

    def test_the_report_says_how_many_reverted_changes_the_gate_sends_back(self):
        cases = [{**c, "shown": {}} for c in Scoring.CASES]
        result, answer = self.run_job(cases, [{"issue": 9}])
        self.assertIn("## Outcome cases\n\nToday's reviewer sends back 2 of 3", answer)
        self.assertIn("- app#30 (reverted by #31): request_changes. It broke the parser.", answer)
        self.assertEqual(result["outcomes"], {"cases": 3, "answered": 3, "caught": 2, "missed": ["app#40"], "unavailable": []})

    def test_outcome_cases_alone_do_not_make_a_run(self):
        result, answer = self.run_job([{**c, "shown": {}} for c in Scoring.CASES])
        self.assertTrue(result["skipped"])
        self.assertEqual(answer, "")

    def test_tickets_that_could_not_be_read_are_said_and_the_rest_goes_on(self):
        why = "control's open tickets could not be read (not asked: control lives on the lab forge)"
        planted = {"case": "app#1", "planted": {"kind": "auth", "what": "a check left out", "file": "a.py", "line": 3}, "reviewer": "gate", "status": "caught"}
        result, answer = self.run_job([], unread=why, defects_=[planted])
        self.assertTrue(answer.startswith(f"**Not scored this run:** {why}, so no experiment"), answer)
        self.assertIn("## Planted defects", answer)
        self.assertTrue(result["ok"])
        # With nothing else to do it writes no digest, and what it says isn't that no ticket waits.
        self.assertEqual(self.run_job([], unread=why)[0]["quiet"], why)
        self.assertEqual(self.run_job([])[0]["quiet"], "no experiment ticket is waiting to be scored")

    def test_only_a_moved_repository_s_list_may_be_missing_and_every_other_failure_stops_the_job(self):
        def listed(error):
            return mock.patch.object(schedule_steps.runtime, "labelled_issues", mock.Mock(side_effect=error))
        moved = GitHubError(0, "GET", "/repos/x/control/issues", "not asked: control lives on the lab forge; GitHub has only a copy")
        with listed(moved), contextlib.redirect_stdout(io.StringIO()) as out:
            issues, why = schedule_steps.own_tickets(fx.cfg(), None)
        self.assertEqual((issues, "could not be read (not asked: control lives on the lab forge" in why, "::warning::" in out.getvalue()), ([], True, True))
        for error in (RateLimited(403, "GET", "/x", "limit", 60), GitHubError(500, "GET", "/x", "oops"), GitHubError(403, "GET", "/x", "not asked: no"),
                      GitHubError(0, "GET", "/x", "network error: timed out")):
            with self.subTest(error=str(error)), listed(error), self.assertRaises(type(error)):
                schedule_steps.own_tickets(fx.cfg(), None)

    def test_no_outcome_cases_no_section(self):
        result, answer = self.run_job([], [{"issue": 9}])
        self.assertNotIn("Outcome cases", answer)
        self.assertNotIn("outcomes", result)


if __name__ == "__main__":
    unittest.main()
