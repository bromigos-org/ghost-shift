"""The Plan's compute kept once a tick (ticket 4146, the 2026-12-19 profile):
`unstick_ok` once for the lines the tick read, `lead_line_ok` once for each
run and time, and `markers.parse_time` once for each value. Each gives the
answers it gave before, and nothing is carried from one tick's planner to the
next (`parse_time` keeps only a pure function of its text)."""

import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import markers, planner  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

AT = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)


def a_planner(lines, good):
    """A planner with these Unstick lines, whose run check says yes to the runs in `good`."""
    made = planner._Planner.__new__(planner._Planner)
    made.unstick_lines = lines
    calls = []

    def run_ok(run, files, match=None, at=None, finish=False):
        calls.append((run, files, at))
        if run == 666:
            raise GitHubError(502, "GET", "actions/runs/666", "Bad Gateway")
        return run in good

    made.run_ok = run_ok
    return made, calls


def line(run, minutes=0, card="app#1"):
    return {"run": run, "at": AT + timedelta(minutes=minutes), "card": card, "repo": "app", "issue": 1, "move": "narrow", "where": "issue"}


class UnstickOk(unittest.TestCase):
    def test_the_same_lines_as_without_the_memo_and_each_run_checked_once(self):
        lines = [line(1), line(2, 1), line(1), line(3, 2), line(1, 5)]
        made, calls = a_planner(lines, good={1, 3})
        plain = [l for l in lines if l["run"] in {1, 3}]
        for _ in range(5):
            self.assertEqual(made.unstick_ok(), plain)
        self.assertEqual(sorted({(c[0], c[2]) for c in calls}), sorted({(l["run"], l["at"]) for l in lines}))
        self.assertEqual(len(calls), len({(l["run"], l["at"]) for l in lines}), "each run and time asked once")

    def test_a_callers_change_to_the_list_it_got_is_not_kept(self):
        made, _ = a_planner([line(1), line(2)], good={1, 2})
        got = made.unstick_ok()
        got.clear()
        self.assertEqual(len(made.unstick_ok()), 2)

    def test_new_lines_are_worked_out_again(self):
        made, _ = a_planner([line(1)], good={1, 2})
        self.assertEqual(len(made.unstick_ok()), 1)
        made.unstick_lines = [line(1), line(2)]
        self.assertEqual(len(made.unstick_ok()), 2, "another list")
        made.unstick_lines.append(line(2, 9))
        self.assertEqual(len(made.unstick_ok()), 3, "the same list, longer")

    def test_nothing_is_carried_to_the_next_ticks_planner(self):
        first, _ = a_planner([line(1)], good={1})
        self.assertEqual(len(first.unstick_ok()), 1)
        second, calls = a_planner([line(1)], good=set())
        self.assertEqual(second.unstick_ok(), [], "the next tick asks again, and its answer counts")
        self.assertEqual(len(calls), 1)


class RealRunCheck(unittest.TestCase):
    """The memo against the real run check (planner.run_ok, starts.checked_run), with a finished run's
    record older than a line it wrote, which the check reads again (refresh_workflow_run)."""

    START = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)

    def record(self, updated_minutes):
        return {"id": 7, "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "schedule", "status": "completed",
                "display_title": "tick", "created_at": markers.iso(self.START), "updated_at": markers.iso(self.START + timedelta(minutes=updated_minutes))}

    def a_planner(self):
        stale, fresh = self.record(2), self.record(40)
        gh = mock.Mock()
        gh.workflow_run.return_value = stale
        gh.refresh_workflow_run.return_value = fresh
        made = planner._Planner.__new__(planner._Planner)
        made.gh, made.control_branch = gh, "main"
        made.cfg = types.SimpleNamespace(org="acme", control_repo="control")
        made._run_cache, made._listed = {}, set()
        return made, gh

    def lines(self):
        # Within the stale record, after it (inside the run, by the refreshed one), after the run ended, before it began.
        # (the run check allows starts.RUN_CLOCK_SLACK, 10 minutes, either side)
        return [line(7, minutes) for minutes in (1, 25, 60, -15)]

    def test_the_memo_answers_as_the_check_does_in_any_order(self):
        for order in (self.lines(), list(reversed(self.lines())), [self.lines()[i] for i in (1, 0, 3, 2)]):
            with self.subTest(order=[l["at"].minute for l in order]):
                memo, _ = self.a_planner()
                got = [memo.lead_line_ok(l) for l in order]
                again = [memo.lead_line_ok(l) for l in order]
                plain = []
                for l in order:
                    each, _ = self.a_planner()
                    plain.append(each.run_ok(l["run"], ("tick.yml",), at=l["at"]))
                self.assertEqual(got, plain)
                self.assertEqual(again, plain)
        memo, gh = self.a_planner()
        self.assertEqual([memo.lead_line_ok(l) for l in self.lines()], [True, True, False, False],
                         "inside the stale record, inside the refreshed one, after the run, before it")
        self.assertTrue(gh.refresh_workflow_run.called, "the line after the stale record had the run read again")

    def test_the_unstick_lines_by_the_real_check(self):
        made, gh = self.a_planner()
        made.unstick_lines = self.lines() * 3
        self.assertEqual([l["at"].minute for l in made.unstick_ok()], [1, 25] * 3)
        self.assertEqual(gh.workflow_run.call_count, 1, "the run read once a tick")


class EqualLength(unittest.TestCase):
    def test_another_list_of_the_same_length_is_worked_out_again(self):
        made, _ = a_planner([line(1), line(2)], good={1})
        self.assertEqual(len(made.unstick_ok()), 1)
        made.unstick_lines = [line(2), line(2, 5)]
        self.assertEqual(made.unstick_ok(), [], "a new list, not the kept answer of the old one")


class LeadLineOk(unittest.TestCase):
    def test_a_failed_read_is_not_kept(self):
        made, calls = a_planner([], good=set())
        for _ in range(2):
            with self.assertRaises(GitHubError):
                made.lead_line_ok(line(666))
        self.assertEqual(len(calls), 2, "asked again, as before")

    def test_the_time_is_part_of_the_question(self):
        made, calls = a_planner([], good={1})
        made.lead_line_ok(line(1))
        made.lead_line_ok(line(1, 30))
        self.assertEqual(len(calls), 2)


class ParseTime(unittest.TestCase):
    def test_the_same_answers_and_errors_as_strptime(self):
        for text in ("2026-12-19T20:00:00Z", "2026-01-01T00:00:00Z", "2026-12-19T20:00:00Z"):
            self.assertEqual(markers.parse_time(text), datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
        for bad in ("2026-12-19 20:00:00", "", "2026-12-19T20:00:00+00:00"):
            with self.assertRaises(ValueError):
                markers.parse_time(bad)
            with self.assertRaises(ValueError):
                markers.parse_time(bad)
        for wrong in (None, 5):
            with self.assertRaises(TypeError):
                markers.parse_time(wrong)
        self.assertIsNotNone(markers.parse_time("2026-12-19T20:00:00Z").tzinfo)

    def test_kept_once_a_value(self):
        markers.parse_time.cache_clear()
        with mock.patch.object(markers, "datetime", wraps=datetime) as wrapped:
            for _ in range(5):
                markers.parse_time("2026-12-19T21:00:00Z")
        self.assertEqual(wrapped.strptime.call_count, 1)


if __name__ == "__main__":
    unittest.main()
