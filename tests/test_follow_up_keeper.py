import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import schedule
from agentlib import ownersdigest, schedules, trackeritems


class FollowUpKeeperTest(unittest.TestCase):
    def setUp(self):
        self.job = schedules.parse("source", """---
name: Source
when: daily 07:00
tools: [tracker-read]
---
Write one finding per line with a short explanation.
""")
        self.issue = {
            "number": 42, "state": "open", "user": {"login": schedule.ACTIONS_BOT},
            "labels": [{"name": "digest"}, {"name": "schedule:source"}], "comments": 0,
            "body": "Missing a retry.\nAlready covered.\nThe alert recovered.\nMissing a timeout.\n\n---\nSchedule `source` (daily).",
        }

    def test_outcomes_wait_for_intake_and_respect_cap(self):
        source = schedule.follow_up_source(self.issue, "digest", {"source": self.job})
        rows = {
            "1": [{"ticket": {"title": "Retry failed report reads", "body": "Retry once on a transient error."}}],
            "2": [{"link": "OPS-1"}],
            "3": [{"reason": "The service recovered and stayed healthy."}],
            "4": [{"ticket": {"title": "Time out report reads", "body": "Bound each call to ten seconds."}}],
        }
        prior, items = schedule.follow_up_outcomes(source, rows, {}, {"OPS-1": "https://tracker.example/ops/1"}, set(), 1, 101)
        self.assertEqual([item["title"] for item in items], ["Retry failed report reads"])
        block = trackeritems.block("follow-up-keeper", 101, items)
        self.assertEqual(trackeritems.requests(block), [("follow-up-keeper", 101, items)])
        key = trackeritems.schedule_key("follow-up-keeper", 101, 1)
        self.assertEqual(prior["1"], [{"filed": key}])
        self.assertNotIn("4", prior)
        self.assertIsNone(schedule.follow_up_closure(self.issue, source, prior, {}))

        outcomes, items = schedule.follow_up_outcomes(source, rows, prior, {"OPS-1": "https://tracker.example/ops/1"}, set(), 1, 102)
        self.assertEqual([item["title"] for item in items], ["Time out report reads"])
        keys = {key: "https://tracker.example/ops/2",
                trackeritems.schedule_key("follow-up-keeper", 102, 1): "https://tracker.example/ops/3"}
        self.assertIsNone(schedule.follow_up_closure(self.issue, source, outcomes, {}))
        closure = schedule.follow_up_closure(self.issue, source, outcomes, keys)
        self.assertEqual(closure["state"], "closed")
        footer = closure["body"].split("## Follow-up outcomes")[1]
        self.assertEqual(footer.count("Filed "), 2)
        self.assertEqual(footer.count("Linked "), 1)
        self.assertEqual(footer.count("No action because "), 1)
        self.assertIn("https://tracker.example/ops/1", footer)
        self.assertIsNone(schedule.follow_up_closure(dict(self.issue, comments=1), source, outcomes, keys))
        self.assertIsNone(schedule.follow_up_closure(dict(self.issue, body="Changed"), source, outcomes, keys))

    def test_unknown_link_and_omitted_line_leave_digest_open(self):
        source = schedule.follow_up_source(self.issue, "digest", {"source": self.job})
        rows = {"1": [{"link": "OPS-404"}], "2": [], "3": [{"reason": "The alert recovered."}]}
        outcomes, items = schedule.follow_up_outcomes(source, rows, {}, {}, set(), 1, 101)
        self.assertEqual(set(outcomes), {"2", "3"})
        self.assertEqual(items, [])
        self.assertIsNone(schedule.follow_up_closure(self.issue, source, outcomes, {}))

    def test_eligibility_leaves_other_closers_and_restricted_issues_alone(self):
        from dataclasses import replace

        for issue, job in (
            (dict(self.issue, user={"login": "member"}), self.job),
            (dict(self.issue, comments=1), self.job),
            (dict(self.issue, body=ownersdigest.stub("source", [])), self.job),
            (dict(self.issue, body=ownersdigest.stub("source", [], False, 30)), self.job),
            (self.issue, replace(self.job, page=True)),
        ):
            with self.subTest(issue=issue, job=job):
                self.assertIsNone(schedule.follow_up_source(issue, "digest", {"source": job}))
