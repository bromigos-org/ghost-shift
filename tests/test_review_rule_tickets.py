"""The shift doctor's `review_rules` check (EXAMPLE-718): a learned rule's
record proposes its promotion or retirement, and a finding nothing covers a
new candidate, each one decision-ready ticket on VECTOR's lane."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
from agentlib import doctor, reviewrules, schedules, verdict
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
RULES = """rules:
  report-matches-what-ran:
    state: candidate
    heading: "Report does not match what ran"
    since: "2026-12-02"
    rule: "What the pull request reports as run must match the diff."
"""


class TheCheck(unittest.TestCase):
    def test_registered(self):
        self.assertIn(("review_rules", doctor.check_review_rules), doctor.CHECKS)
        self.assertIn("review_rules", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("review_rules", schedules.DOCTOR_CHECKS)

    def test_one_ticket_per_rule_and_proposal(self):
        data = {"control_repo": "control", "review_rules": {"day": "2026-12-02", "rules": [
            {"id": "report-matches-what-ran", "state": "candidate", "heading": "Report does not match what ran", "given": 4, "catches": 3, "holds": 0,
             "proposal": "promote"},
            {"id": "old", "state": "active", "heading": "An old rule", "given": 3, "catches": 0, "holds": 3, "proposal": "disable"}],
            "new": [{"heading": "Swallowed error", "given": 4, "catches": 1, "holds": 0}]}}
        promote, retire, new = doctor.check_review_rules(data)
        self.assertEqual((promote.lane, promote.repo, promote.action), ("lead", "control", "ticket"))
        self.assertEqual(promote.ticket_title, 'Review rule: make "Report does not match what ran" active')
        self.assertIn("from `candidate` to `active`", promote.ticket_body)
        self.assertIn("given 4, caught 3, held 0", promote.ticket_body)
        self.assertEqual(retire.ticket_title, 'Review rule: retire "An old rule"')
        self.assertIn("from `active` to `disabled`", retire.ticket_body)
        self.assertEqual(new.ticket_title, 'Review rule: try "Swallowed error" as a candidate')
        self.assertEqual(len({f.key for f in (promote, retire, new)}), 3)
        self.assertEqual(doctor.check_review_rules({"review_rules": {}}), [])


class TheCollector(unittest.TestCase):
    def test_it_reads_the_reviews_ledger_and_proposes(self):
        def line(at, verdict_, reason):
            result = verdict.evaluate('{"verdict":"' + verdict_ + '","risk":"low","reasons":["' + reason + '"],"reviewed_paths":[],"omitted_paths":[],'
                                      '"complete":true,"limitations":[]}', changed=[])
            return {"body": verdict.render_ledger_comment(result, "app", issue, "a" * 40, "gate", model="m"), "user": {"login": ACTIONS_BOT},
                    "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        comments = []
        for issue in (1, 2, 3):
            comments += [line(NOW - timedelta(days=3, hours=issue), "request_changes", "Report does not match what ran: the PR says a test ran."),
                         line(NOW - timedelta(days=2, hours=issue), "approve", "[ok] Fine.")]
        gh = mock.Mock()
        gh.paginate.return_value = [{"title": "Reviews 2026-12", "number": 9}]
        gh.comments.return_value = comments
        collector = doctor_steps.Collector(gh, "acme", [], NOW, control_repo="control")
        with mock.patch.object(reviewrules, "load", lambda root=None: reviewrules.parse(RULES)):
            found = collector.review_rules()
        (rule,) = found["rules"]
        self.assertEqual((rule["id"], rule["catches"], rule["proposal"]), ("report-matches-what-ran", 3, "promote"))
        self.assertIn("must match the diff", rule["rule"])


if __name__ == "__main__":
    unittest.main()
