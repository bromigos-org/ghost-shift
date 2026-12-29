"""A manual shift doctor run's search for a stopped part's latest available
error line before the day (control#6468; docs/shift-doctor.md, "A manual run
reads further back").

The scheduled doctor quotes the day's newest failed run. A manual run
(`doctor.py local`) of a part that is past the company's limit also walks
the part's failed runs from its whole history, newest created first, page
by page through GitHub's filtered run lists (`status=failure` and
`status=timed_out`, merged by creation), reading each for its error line
until one has one or `ERROR_LOOKUPS` runs were read.

The stand-ins are the ones of tests/test_doctor_planner_history.py: the
control repository's Actions API as GitHub's REST API (version 2022-11-28)
documents it, cited there, and the real client over it one page per
request (`served`), refusing what GitHub refuses (a bad `status` or
`per_page`, an unknown run or check run)."""

import unittest

import fake_github as fx  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor
from agentlib.github import GitHubError

from test_doctor_planner_history import TICK_ERROR, RunsGitHub, failed_job, gh_run, report, served

EXIT_ONLY = [{"annotation_level": "failure", "message": "Process completed with exit code 1."}]
OLD_ERROR = "ValueError: business.yml: limits.tick_minutes is not a number"
TIMED_OUT_ERROR = "The job running on runner lane-1 has exceeded the maximum execution time of 30 minutes."


def silent_failures(numbers, first_minutes_ago):
    """Failed ticks before the day whose failed job printed only the runner's exit line: no error line."""
    runs = [gh_run(n, first_minutes_ago + 10 * i, "failure") for i, n in enumerate(numbers)]
    jobs = {n: failed_job(n * 10, "Plan") for n in numbers}
    notes = {n * 10: list(EXIT_ONLY) for n in numbers}
    return runs, jobs, notes


def failure_pages(asked, status="failure"):
    return [params.get("page") for path, params in asked if path.endswith("tick.yml/runs") and params.get("status") == status]


class LatestErrorOnALaterPage(unittest.TestCase):
    def test_the_error_line_on_the_second_page_of_failures_is_found(self):
        """No run failed in the day; the 12 newest failed ticks before it left
        no error line, the 13th (on the second page of 10) did. The real
        client asks page 1, then page 2, and the finding quotes it."""
        runs, jobs, notes = silent_failures(range(1, 13), 2000)
        runs.append(gh_run(13, 2200, "failure"))
        jobs[13], notes[130] = failed_job(130, "Plan"), [{"annotation_level": "failure", "message": OLD_ERROR}]
        runs.append(gh_run(50, 3000))                          # the last success, two days ago
        gh, asked = served(RunsGitHub(runs, [gh_run(101, 5)], jobs=jobs, notes=notes))
        data, (finding,) = report(gh)
        self.assertEqual(finding.key, "planner_stopped:stopped")
        self.assertEqual(failure_pages(asked), ["1", "2"], "page 1 of failures, then page 2, then no more")
        self.assertEqual(data["planner"]["error_search"]["tick"], {"read": 13, "why": ""})
        self.assertNotIn("heartbeat", data["planner"]["error_search"], "the wake-up job is fresh: no search")
        self.assertIn("No run of it failed in the last day. Its latest error line, from an earlier failed run at 2026-12-14T04:20:00Z "
                      f"([the run](https://github.com/acme/control/actions/runs/13)) in Tick / Plan: {OLD_ERROR}", finding.summary)

    def test_on_one_page_alone_the_error_is_missed(self):
        """The same failures with the 13th gone: twelve runs, none with an
        error line, and the finding says no run failed in the day, as the
        scheduled doctor would. This is what the test above tells apart."""
        runs, jobs, notes = silent_failures(range(1, 13), 2000)
        runs.append(gh_run(50, 3000))
        gh, asked = served(RunsGitHub(runs, [gh_run(101, 5)], jobs=jobs, notes=notes))
        data, (finding,) = report(gh)
        self.assertEqual(failure_pages(asked), ["1", "2"])
        self.assertEqual(data["planner"]["error_search"]["tick"], {"read": 12, "why": ""})
        self.assertIn("No run of it failed in the runs read (the last day's)", finding.summary)


class TheDaysNewestStaysNamed(unittest.TestCase):
    def test_a_startup_failure_today_keeps_its_line_and_adds_the_earlier_error(self):
        runs = [gh_run(1, 40, "startup_failure"), gh_run(2, 1700, "failure"), gh_run(3, 3000)]
        gh = RunsGitHub(runs, [gh_run(101, 5)], jobs={2: failed_job(20, "Plan")},
                        notes={20: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        data, (finding,) = report(gh)
        self.assertIn("Its newest failed run at 2026-12-15T16:20:00Z ([the run](https://github.com/acme/control/actions/runs/1)) never "
                      "started (`startup_failure`): GitHub refused the workflow file or its start. Its latest error line, from an earlier "
                      f"failed run at 2026-12-14T12:40:00Z ([the run](https://github.com/acme/control/actions/runs/2)) in Tick / Plan: {TICK_ERROR}",
                      finding.summary)
        self.assertEqual(data["planner"]["failed"]["tick"]["id"], 1, "the day's newest failed run stays the one named")

    def test_a_day_with_an_error_line_reads_nothing_more(self):
        gh = RunsGitHub([gh_run(1, 40, "failure"), gh_run(2, 1700, "failure"), gh_run(3, 3000)], [gh_run(101, 5)],
                        jobs={1: failed_job(10, "Plan"), 2: failed_job(20, "Plan")},
                        notes={10: [{"annotation_level": "failure", "message": TICK_ERROR}], 20: [{"annotation_level": "failure", "message": OLD_ERROR}]})
        data, (finding,) = report(gh)
        self.assertEqual(failure_pages(gh.asked), [])
        self.assertEqual(data["planner"]["error_search"], {})
        self.assertNotIn(OLD_ERROR, finding.summary)


class Merged(unittest.TestCase):
    def test_a_newer_timed_out_run_wins_over_an_older_failure(self):
        runs = [gh_run(1, 1600, "timed_out"), gh_run(2, 1700, "failure"), gh_run(3, 3000)]
        gh = RunsGitHub(runs, [gh_run(101, 5)], jobs={1: failed_job(10, "Plan"), 2: failed_job(20, "Plan")},
                        notes={10: [{"annotation_level": "failure", "message": TIMED_OUT_ERROR}],
                               20: [{"annotation_level": "failure", "message": OLD_ERROR}]})
        data, (finding,) = report(gh)
        self.assertIn(TIMED_OUT_ERROR, finding.summary)
        self.assertNotIn(OLD_ERROR, finding.summary)
        self.assertEqual(data["planner"]["error_search"]["tick"]["read"], 1)


class Bounded(unittest.TestCase):
    def test_it_stops_after_the_lookups_it_may_read(self):
        runs, jobs, notes = silent_failures(range(1, 41), 2000)
        runs.append(gh_run(50, 3000))
        gh, asked = served(RunsGitHub(runs, [gh_run(101, 5)], jobs=jobs, notes=notes))
        data, (finding,) = report(gh)
        self.assertEqual(data["planner"]["error_search"]["tick"], {"read": doctor_steps.ERROR_LOOKUPS, "why": "budget"})
        read_jobs = [path for path, _params in asked if path.endswith("/jobs")]
        self.assertEqual(len(read_jobs), doctor_steps.ERROR_LOOKUPS, "each run's jobs once, no more runs than the budget")
        self.assertEqual(finding.key, "planner_stopped:stopped")

    def test_a_page_that_cannot_be_read_is_a_problem_line(self):
        gh = RunsGitHub([gh_run(1, 3000)], [gh_run(101, 5)])
        real = gh.paginate

        def paginate(path, params=None, key=None, max_pages=50):
            if (params or {}).get("status") in ("failure", "timed_out"):
                raise GitHubError(502, "GET", path, "bad gateway")
            return real(path, params, key, max_pages)
        gh.paginate = paginate
        collector = doctor_steps.Collector(gh, "acme", [], fx_taken(), control_repo="control", tick_minutes=10, planner_cycles=3,
                                           enabled="true", whole_history=True)
        runs = collector.tick_runs()
        found = collector.planner(runs)
        self.assertEqual(found["error_search"]["tick"], {"read": 0, "why": ""})
        self.assertTrue(any("tick runs that ended in failure, page 1: 502" in p for p in collector.problems), collector.problems)
        (finding,) = doctor.check_planner_stopped({"control_repo": "control", "taken_at": "2026-12-15T17:00:00Z", "tick_runs": runs, "planner": found})
        self.assertEqual(finding.key, "planner_stopped:stopped")


class OnlyWhenItMatters(unittest.TestCase):
    def test_a_running_part_is_not_searched(self):
        gh = RunsGitHub([gh_run(1, 5), gh_run(2, 1700, "failure")], [gh_run(101, 5)])
        data, (finding,) = report(gh)
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertEqual(data["planner"]["error_search"], {})
        self.assertEqual(failure_pages(gh.asked), [])

    def test_a_scheduled_run_never_searches(self):
        gh = RunsGitHub([gh_run(1, 3000), gh_run(2, 1700, "failure")], [gh_run(101, 5)], jobs={2: failed_job(20, "Plan")},
                        notes={20: [{"annotation_level": "failure", "message": OLD_ERROR}]})
        data, (finding,) = report(gh, manual=False)
        self.assertNotIn("error_search", data["planner"])
        self.assertEqual(failure_pages(gh.asked), [])
        self.assertNotIn(OLD_ERROR, finding.summary)


def fx_taken():
    from test_doctor_planner_history import TAKEN
    return TAKEN


if __name__ == "__main__":
    unittest.main()
