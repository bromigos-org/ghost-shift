"""Pass the planner's and feed's actual schedule output to the catalog."""

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import fake_github as fg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import session_tick
from agentlib import feed, planner, schedules


class ScheduleEffective(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.write_job("weekdays 07:00")
        self.gh = fg.FakeGitHub()
        self.gh.add_repo("control")
        self.cfg = fg.cfg()
        jobs = schedules.load_all(self.directory)
        self.plan = planner.build_plan(self.cfg, self.gh, fg.NOW, 2, jobs, facts=feed.collect)
        self.feed = feed.build(self.cfg, self.gh, self.plan, jobs, fg.NOW)
        self.reader = session_tick.Reader(self.gh, self.cfg, fg.NOW + timedelta(minutes=15), False)

    def write_job(self, when):
        (self.directory / "morning.md").write_text(
            f"---\nname: Morning digest\nwhen: {when}\ntools: [tracker-read]\nmay_file: 0\n---\nWrite a digest of the changes since the last run.\n",
            encoding="utf-8",
        )

    def catalog(self):
        with patch.object(session_tick, "schedules_dir", return_value=self.directory):
            return session_tick.catalog(self.reader, "acme", self.feed, None, [], plan=self.plan)

    def test_matching_planner_rule_sets_effective_at(self):
        (event,) = self.catalog()
        self.assertEqual(event["payload"]["when"], "weekdays 07:00")
        self.assertEqual(event["payload"]["effective_at"], self.plan["generated_at"])
        self.assertNotEqual(event["occurred_at"], event["payload"]["effective_at"])
        self.assertEqual(self.reader.warnings, [])

    def test_new_clock_rule_is_deferred_with_a_warning(self):
        self.write_job("weekdays 08:00")
        self.assertEqual(self.catalog(), [])
        self.assertTrue(any("morning" in warning and "deferred" in warning for warning in self.reader.warnings))

    def test_bad_plan_rows_do_not_discard_matching_rows(self):
        self.plan["schedules"].extend([None, {"id": "morning"}, {"when": "weekdays 08:00"},
                                       {"id": [], "when": "weekdays 08:00"}])
        (event,) = self.catalog()
        self.assertEqual(event["payload"]["effective_at"], self.plan["generated_at"])

    def test_null_schedule_list_still_publishes_without_effective_at(self):
        self.plan["schedules"] = None
        (event,) = self.catalog()
        self.assertNotIn("effective_at", event["payload"])
