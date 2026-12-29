"""The house rules, one at a time (agentlib/houserules.py; decision
20261203-015424): each rule's id, area and the findings it covers, never in
a prompt; the shift doctor's `house_rules` check."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
from agentlib import config, doctor, houserules, prompts, schedules, verdict
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)


def ours() -> str:
    with open(os.path.join(config.repo_root(), "prompts", "house-rules.md"), encoding="utf-8") as handle:
        return handle.read()


class TheRules(unittest.TestCase):
    def test_every_rule_has_its_id_and_none_of_it_reaches_a_prompt(self):
        rules = houserules.parse(ours())
        self.assertEqual([r["id"] for r in rules], ["check-known", "verify-claim", "say-how-sure", "stand-ins", "failing-repro", "targeted-checks", "real-data"])
        self.assertEqual(ours().count("\n- "), len(rules), "every bullet is a rule with an id")
        text = prompts.house_rules()
        self.assertNotIn("<!--", text)
        self.assertNotIn("<a id", text)
        self.assertIn("- **Verify before you claim.**", text)

    def test_what_cites_a_rule(self):
        (stand_ins,) = [r for r in houserules.parse(ours()) if r["id"] == "stand-ins"]
        (verify,) = [r for r in houserules.parse(ours()) if r["id"] == "verify-claim"]
        self.assertTrue(houserules.matches(stand_ins, "Stand-in more generous than the real thing"))
        self.assertTrue(houserules.matches(verify, "Correct the receipt's empty-title claim"), "a prefix")
        self.assertTrue(houserules.matches(verify, "Something else", "As house rule verify-claim says, the PR claims a run it did not make."))
        self.assertFalse(houserules.matches(stand_ins, "Fix without a failing reproduction"))

    def test_the_record(self):
        rules = houserules.parse(ours())
        verdicts = [{"repo": "app", "issue": 1, "first": True, "approved": False, "reasons": [("Stand-in more generous than the real thing", "x")]},
                    {"repo": "app", "issue": 1, "first": False, "approved": True, "reasons": []},
                    {"repo": "app", "issue": 2, "first": True, "approved": True, "reasons": []}]
        rows = {r["id"]: r for r in houserules.record(rules, verdicts)}
        self.assertEqual((rows["stand-ins"]["cited"], rows["stand-ins"]["tickets"]), (1, 1))
        self.assertEqual((rows["check-known"]["cited"], rows["check-known"]["runs"], rows["check-known"]["first_pass"]), (0, 2, 1))


class TheCheck(unittest.TestCase):
    def test_registered(self):
        self.assertIn(("house_rules", doctor.check_house_rules), doctor.CHECKS)
        self.assertIn("house_rules", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("house_rules", schedules.DOCTOR_CHECKS)

    def test_unused_and_often_cited_are_one_ticket_each(self):
        rows = [{"id": "check-known", "title": "Check what is known", "area": "all", "cited": 0, "tickets": 0, "runs": 20, "first_pass": 12},
                {"id": "stand-ins", "title": "Stand-ins", "area": "code", "cited": 14, "tickets": 9, "runs": 20, "first_pass": 12},
                {"id": "verify-claim", "title": "Verify", "area": "all", "cited": 3, "tickets": 3, "runs": 20, "first_pass": 12}]
        unused, often = doctor.check_house_rules({"control_repo": "control", "house_rules": {"rows": rows, "verdicts": 30}})
        self.assertEqual((unused.lane, unused.ticket_title), ("lead", "House rules: 1 cited by no finding in 30 days"))
        self.assertEqual(often.ticket_title, "House rules: 1 cited 10+ times in 30 days")
        self.assertIn("`stand-ins` (Stand-ins): cited 14 times on 9 tickets; 12 of 20 first reviews passed", often.evidence[0])
        self.assertEqual(doctor.check_house_rules({"house_rules": {"rows": rows, "verdicts": 0}}), [], "no reviews read: nothing said")

    def test_the_collector(self):
        def line(at, verdict_, reason):
            result = verdict.evaluate('{"verdict":"' + verdict_ + '","risk":"low","reasons":["' + reason + '"],"reviewed_paths":[],"omitted_paths":[],'
                                      '"complete":true,"limitations":[]}', changed=[])
            return {"body": verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", model="m"), "user": {"login": ACTIONS_BOT},
                    "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        gh = mock.Mock()
        gh.paginate.return_value = [{"title": "Reviews 2026-12", "number": 9}]
        gh.comments.return_value = [line(NOW - timedelta(days=3), "request_changes", "Stand-in more generous than the real thing: the fake accepts anything."),
                                    line(NOW - timedelta(days=2), "approve", "[ok] Fine.")]
        found = doctor_steps.Collector(gh, "acme", [], NOW, control_repo="control").house_rules()
        rows = {r["id"]: r for r in found["rows"]}
        self.assertEqual((found["verdicts"], rows["stand-ins"]["cited"], rows["stand-ins"]["runs"], rows["stand-ins"]["first_pass"]), (2, 1, 1, 0))


if __name__ == "__main__":
    unittest.main()
