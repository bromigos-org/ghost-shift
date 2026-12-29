"""`reports_into` in a schedule file: the line of work a job reports into
(ticket 5769, part 1 of 4). Only the schedule key is checked here; posting
into the line and the digest's text are the later parts.

The key shapes mirror what the session store takes as a line target,
sessions/sessions.py `check_target` (lines.LINE_RE for a module's key,
`_PREFIXED_LINE_RE` for `project:` and `repo:`), so a key this file
accepts is one the store would route to the same line."""

import unittest
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import schedules


def make(extra=""):
    return schedules.parse("job", f"---\nname: Job\nwhen: weekdays 07:00\ntools: [github-read]\n{extra}---\nSay what happened in the last day.\n")


class Valid(unittest.TestCase):
    def test_without_the_key_the_parser_asks_the_check_and_keeps_its_answer(self):
        # The parser itself decides "no key": it hands the check `given=False`
        # and puts what the check answers on the schedule, not the field's default.
        seen = []

        def check(schedule_id, value, given):
            seen.append((value, given))
            return "answered"

        with mock.patch.object(schedules, "_reports_into", check):
            self.assertEqual(make().reports_into, "answered")
            self.assertEqual(make("reports_into: repo:site\n").reports_into, "answered")
        self.assertEqual(seen, [("", False), ("repo:site", True)])

    def test_the_check_answers_nothing_for_a_missing_key_and_refuses_an_empty_one(self):
        self.assertEqual(schedules._reports_into("job", "", False), "")
        with self.assertRaises(schedules.ScheduleError):
            schedules._reports_into("job", "", True)

    def test_a_module_line_by_its_key(self):
        self.assertEqual(make("reports_into: Ghost engine\n").reports_into, "Ghost engine")
        self.assertEqual(make("reports_into: 9f1c2d3e-aaaa-4bbb-8ccc-0123456789ab\n").reports_into, "9f1c2d3e-aaaa-4bbb-8ccc-0123456789ab")

    def test_a_module_line_with_its_prefix_is_kept_as_the_store_keys_it(self):
        # The store strips `module:` from a line target (check_target); the schedule keeps the same ref.
        self.assertEqual(make("reports_into: module:Ghost engine\n").reports_into, "Ghost engine")

    def test_a_project_line(self):
        self.assertEqual(make("reports_into: project:BROMI\n").reports_into, "project:BROMI")

    def test_a_repository_line(self):
        self.assertEqual(make("reports_into: repo:site\n").reports_into, "repo:site")
        self.assertEqual(make("reports_into: repo:bromigos.org\n").reports_into, "repo:bromigos.org")


class Malformed(unittest.TestCase):
    def refused(self, value):
        with self.assertRaises(schedules.ScheduleError) as caught:
            make(f"reports_into: {value}\n")
        self.assertIn("reports_into", str(caught.exception))

    def test_a_module_prefix_before_a_repository_is_refused_not_redirected(self):
        self.refused("module:repo:site")

    def test_a_module_prefix_before_a_project_is_refused_not_redirected(self):
        self.refused("module:project:BROMI")

    def test_a_doubled_module_prefix_is_refused(self):
        self.refused("module:module:Ghost engine")

    def test_empty_keys_are_refused(self):
        for value in ('""', '"module:"', '"project:"', '"repo:"'):
            with self.subTest(value=value):
                self.refused(value)

    def test_unknown_prefixes_and_nested_ones_are_refused(self):
        for value in ("team:core", "project:repo:site", "repo:project:BROMI", "repo:a/b", "project:BROMI 7", '"-dash"', '"module: Ghost engine"'):
            with self.subTest(value=value):
                self.refused(value)

    def test_too_long_keys_are_refused(self):
        self.refused("a" * 65)
        self.refused("module:" + "a" * 65)
        self.refused("project:" + "a" * 57)
        self.refused("repo:" + "a" * 57)

    def test_longest_keys_still_parse(self):
        self.assertEqual(make(f"reports_into: {'a' * 64}\n").reports_into, "a" * 64)
        self.assertEqual(make(f"reports_into: repo:{'a' * 56}\n").reports_into, "repo:" + "a" * 56)

    def test_not_a_string_is_refused(self):
        self.refused("[repo:site]")
        self.refused("5")
        self.refused("true")

    def test_an_owners_only_job_never_reports_into_a_line(self):
        # A line's channel is read by every member; an owners-only digest must not land there.
        with self.assertRaises(schedules.ScheduleError) as caught:
            make("audience: owners\nreports_into: repo:site\n")
        self.assertIn("reports_into", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
