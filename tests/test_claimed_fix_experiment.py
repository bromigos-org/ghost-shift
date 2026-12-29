"""The experiment for the reviewer's "claimed fix without proof" rule (ticket 5415,
control#5830), staged in docs/schedules.md for the experiments job.

A ghost may not write the rule into prompts/review.md (decision
20261222-203500), so it goes to the replay suite as an experiment: an open
issue of this repository whose body carries the block. These checks hold the
staged block to the job's own parser (agentlib/experiments.py `parse`), to
today's rubric (`apply`) and to the job's prepare step
(schedule.experiment_inputs); the gate's answers themselves come only from the
live job, which this test cannot call."""

import re
import unittest
from pathlib import Path

import fake_github as fx
from test_half_finished_refactor_experiment import ExperimentIssues

from agentlib import experiments, markers, planner
import schedule


ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "schedules.md"
RUBRIC = ROOT / "prompts" / "review.md"
TITLE = "**Staged: claimed fix without proof**"
RULE = "12. No claimed fix without proof."


def staged() -> tuple[str, str]:
    """(the paragraph that introduces it, the block as a person pastes it)."""
    text = DOC.read_text(encoding="utf-8")
    start = text.index(TITLE)
    found = re.compile(r"^### Experiment\n\n```json\n[^\n]+\n```\n", re.M).search(text, start)
    assert found, "docs/schedules.md lost the staged Experiment block"
    return text[start:found.start()], found.group(0)


class StagedBlock(unittest.TestCase):
    def setUp(self):
        self.intro, self.block = staged()
        self.proposal = experiments.parse(self.block)
        self.today = RUBRIC.read_text(encoding="utf-8")

    def test_the_job_parser_takes_it(self):
        self.assertIsNotNone(self.proposal, "experiments.parse refuses the staged block")
        self.assertEqual((self.proposal["target"], self.proposal["set"]), ("prompts/review.md", "capability"))

    def test_the_version_the_doc_names_is_the_block(self):
        named = re.search(r"its version is `([0-9a-f]{16})`", self.intro)
        self.assertIsNotNone(named)
        self.assertEqual(named.group(1), experiments.fingerprint(self.proposal))

    def test_today_rubric_does_not_have_the_rule(self):
        self.assertNotIn("No claimed fix without proof", self.today)

    def test_it_lands_as_check_twelve_after_check_eleven(self):
        candidate = experiments.apply(self.today, self.proposal)
        self.assertIsNotNone(candidate, "the text to find is not in today's rubric exactly once")
        checks = candidate.partition("## Check, in order")[2].partition("\n## ")[0]
        self.assertEqual(checks.count(RULE), 1)
        line = next(row for row in checks.splitlines() if row.startswith(RULE))
        for words in ("the diff changes the code the concern names", "a test or check covers that change",
                      "may be closed with a reason instead of a change", 'Start that reason with "Claimed fix without proof:"'):
            self.assertIn(words, line)
        self.assertLess(checks.index("11. No swallowed errors."), checks.index(RULE))
        # Nothing else of the rubric moves: take the rule out and today's text is back.
        self.assertEqual(candidate.replace("\n" + line, "", 1), self.today)

    def test_the_find_is_the_end_of_check_eleven(self):
        # The doc says the exact find is the end of check 11, so the rule lands
        # right after it. A rubric edit that moves that sentence elsewhere, or
        # adds a check 12, makes this staging wrong before the job runs.
        checks = self.today.partition("## Check, in order")[2].partition("\n## ")[0]
        rows = checks.splitlines()
        (eleven,) = [row for row in rows if row.startswith("11. ")]
        self.assertTrue(eleven.endswith(self.proposal["find"]), "the staged find is not the end of check 11")
        self.assertFalse(any(row.startswith("12. ") for row in rows), "today's rubric already has a check 12")


class PreparedForTheJob(unittest.TestCase):
    def test_an_open_issue_with_the_block_is_prepared_with_the_candidate(self):
        _intro, block = staged()
        proposal = experiments.parse(block)
        cfg = fx.cfg()
        gh = ExperimentIssues()
        gh.add_repo(fx.CONTROL)
        gh.add_repo("app")
        gh.control_issues.append(dict(fx.issue(5830), body="The experiment replay for the reviewer proof rule.\n\n" + block))
        gh.state_issue(experiments.TITLE, 12, month=f"{schedule.runtime.now():%Y-%m}")
        gh.state_issue(planner.RUNS_TITLE, 13, [fx.comment(markers.merged_marker("app", 1, 11, fx.TIP, 1, "queue"), user=fx.ACTIONS_BOT, at=fx.ago())])
        gh.state_issue(planner.REVIEWS_TITLE, 14, [
            fx.ledger("app", 1, fx.SHA2, "request_changes", "low", base=fx.SHA, at=fx.ago(days=1)),
            fx.ledger("app", 1, fx.TIP, "approve", "low", base=fx.SHA, at=fx.ago()),
        ])
        gh.add_issue("app", 1)
        gh.comparisons = {f"repos/{fx.ORG}/app/compare/{fx.SHA}...{fx.SHA2}": {"files": [{"filename": "app.py", "patch": "@@ -1 +1 @@\n-a\n+b"}]}}
        (item,) = schedule.experiment_inputs(cfg, gh, fx.NOW, schedule.own_tickets(cfg, gh)[0])
        today = RUBRIC.read_text(encoding="utf-8")
        self.assertEqual((item["issue"], item["version"]), (5830, experiments.fingerprint(proposal)))
        self.assertEqual(item["candidate"], experiments.apply(today, proposal))
        self.assertIn(RULE, item["candidate"])
        self.assertEqual([case["repo"] for case in item["cases"]], ["app"])

    def test_a_version_already_on_the_ledger_is_not_prepared_again(self):
        _intro, block = staged()
        proposal = experiments.parse(block)
        cfg = fx.cfg()
        gh = ExperimentIssues()
        gh.add_repo(fx.CONTROL)
        gh.control_issues.append(dict(fx.issue(5830), body=block))
        line = experiments.comment(fx.CONTROL, 5830, experiments.fingerprint(proposal), "dropped", 1, {"cases": 0})
        gh.state_issue(experiments.TITLE, 12, [fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago())])
        self.assertEqual(schedule.experiment_inputs(cfg, gh, fx.NOW, schedule.own_tickets(cfg, gh)[0]), [])


if __name__ == "__main__":
    unittest.main()
