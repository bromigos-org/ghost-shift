"""The retro's block of which scheduled jobs' findings became work
(scripts/agentlib/retro.py `job_findings`; docs/schedules.md "The retro"): for each scheduled job, the tickets it proposed, how many of
those a ghost started within 7 days, and how many merged.

The fixture ledgers are written by the engine's own writers
(ghosttickets.request_comment and comment, trackeritems.comment,
markers.run_marker and merged_marker) and read back by its own readers, so
a line the real ledgers would not hold is not here either.

    python3 -m unittest discover -s tests -p test_retro_job_findings.py
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import ghosttickets, markers, retro, trackeritems  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
SHA = "a" * 40
CONTROL = "agents"
BOT = "acme-agents[bot]"

# Two scheduled jobs' runs (their run names would say `schedule <id>`).
SCOUT_RUN, DOCTOR_RUN, OLD_RUN = 7001, 7002, 7003
JOBS_BY_RUN = {SCOUT_RUN: "ideas-scout", OLD_RUN: "ideas-scout"}


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def said(body: str, at: datetime, user: str = ACTIONS_BOT) -> dict:
    return {"user": {"login": user}, "body": body, "created_at": iso(at), "updated_at": iso(at)}


def item(title: str) -> dict:
    return {"title": title, "why": "The parser stops one line early when a file has no newline at the end.", "kind": "fix", "repo": "app",
            "acceptance": "A file without a final newline parses all its lines.", "size": 30, "evidence": ["src/parser.py:41"],
            "what": "The parser reads the files people upload.", "if_accepted": "A ghost fixes the parser and adds a test for it.",
            "if_declined": "Files without a final newline keep losing a line.", "risk": "Small: about 30 lines, low risk."}


def ghost_line(run: int, n: int, issue: int, outcome: str, at: datetime) -> dict:
    block = {"kind": "fix", "max_changed_lines": 300, "paths": [], "size": 30, "title": f"Ticket {run}/{n}", "source": "schedule",
             "ghost": "", "role": "", "session": "", "where": "github" if issue else ""}
    rule = {"start": "ok", "propose": "autostart-off", "never": "duplicate"}[outcome]
    return said(ghosttickets.comment(ghosttickets.key(run, "schedule", n), "app", issue, outcome, rule, (CONTROL, 500), 0, 9000, block, "a note"), at)


def tracker_line(key: str, source: str, at: datetime) -> dict:
    made = trackeritems.item(key, "BROMI", f"Item {key}", "Its text.")
    return said(trackeritems.comment("plane", source, 9100, made, "for the tracker"), at)


def ledgers():
    """The ideas scout proposed four tickets in the window (three through the
    ghost tickets' intake, one to the tracker) and one before it; the shift
    doctor proposed two to the tracker; the weekly recap proposed nothing."""
    reviews = [
        # ideas-scout, run 7001, three items, 6 days ago.
        said(ghosttickets.request_comment(CONTROL, 500, 0, SCOUT_RUN, "schedule", [item("Stop the parser from dropping a last line"),
                                                                                  item("Speed up the parser's reads"),
                                                                                  item("Keep the parser's old behaviour")]), ago(days=6)),
        # ideas-scout, run 7003, 20 days ago: outside the 14 days.
        said(ghosttickets.request_comment(CONTROL, 400, 0, OLD_RUN, "schedule", [item("Make the parser faster on big files")]), ago(days=20)),
        # A ghost's own proposal from a work run: not a scheduled job's.
        said(ghosttickets.request_comment("app", 12, 13, 8000, "author", [item("Make the parser report its errors")]), ago(days=5)),
        # The same shape, but not written by the bot: never counted.
        said(ghosttickets.request_comment(CONTROL, 501, 0, SCOUT_RUN, "schedule", [item("Fake ticket from someone else")]), ago(days=4), user="mallory"),
    ]
    ghosts = [
        ghost_line(SCOUT_RUN, 1, 41, "start", ago(days=6) + timedelta(minutes=10)),
        ghost_line(SCOUT_RUN, 2, 42, "propose", ago(days=6) + timedelta(minutes=10)),
        ghost_line(SCOUT_RUN, 3, 0, "never", ago(days=6) + timedelta(minutes=10)),
        ghost_line(OLD_RUN, 1, 30, "start", ago(days=20)),
    ]
    tracker = [
        tracker_line(f"schedule/ideas-scout/{SCOUT_RUN}/4", "schedule:ideas-scout", ago(days=6)),
        tracker_line("finding/0123456789abcdef/20261215", "schedule:shift-doctor", ago(days=7, hours=12)),
        tracker_line("finding/fedcba9876543210/20261218", "schedule:shift-doctor", ago(days=4)),
        # The lead's own item: not a scheduled job's.
        tracker_line("lead/" + "b" * 32, "lead:pile", ago(days=3)),
    ]
    runs = [
        # app#41: started the same hour, merged two days later.
        said(markers.run_marker("start", "app", 41, markers.epoch_of(ago(days=6)), run=9201), ago(days=6) + timedelta(hours=1)),
        said(markers.merged_marker("app", 41, 141, SHA, 9202, "tick"), ago(days=4)),
        # app#42: a ghost started it five days after it was proposed; not merged.
        said(markers.run_marker("start", "app", 42, markers.epoch_of(ago(days=1)), run=9203), ago(days=1)),
        # app#60 (the doctor's second finding's GitHub copy): started two days after it was filed, and merged.
        said(markers.run_marker("start", "app", 60, markers.epoch_of(ago(days=2)), run=9204), ago(days=2)),
        said(markers.merged_marker("app", 60, 160, SHA, 9205, "tick"), ago(days=1)),
        # app#59 (the doctor's first finding's copy): started 7 days and a half after it was filed: too late to count.
        said(markers.run_marker("start", "app", 59, "0", run=9206), NOW),
        # app#30, the old proposal: started and merged, but outside the window.
        said(markers.run_marker("start", "app", 30, "0", run=9207), ago(days=19)),
        said(markers.merged_marker("app", 30, 130, SHA, 9208, "tick"), ago(days=18)),
    ]
    # {Tracker key: (repo, issue, when the copy was recorded)}: the later of its Findings line and its tracker source line.
    copies = {"finding/0123456789abcdef/20261215": ("app", 59, ago(days=7, hours=11)),
              "finding/fedcba9876543210/20261218": ("app", 60, ago(days=3, hours=23))}
    return reviews, ghosts, tracker, runs, copies


def numbers(jobs=("ideas-scout", "shift-doctor", "weekly-recap")):
    reviews, ghosts, tracker, runs, copies = ledgers()
    return retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                              trackeritems.lines(tracker, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                              markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=jobs, jobs_by_run=JOBS_BY_RUN, copies=copies)


class JobFindings(unittest.TestCase):
    def test_the_fixture_ledgers_read_back_whole(self):
        """Every fixture line is one the engine's readers take: nothing
        is dropped as malformed, so the counts below are the block's own."""
        reviews, ghosts, tracker, runs, _ = ledgers()
        self.assertEqual(len(ghosttickets.request_entries(reviews, ACTIONS_BOT)), 3, "the one not by the bot is refused")
        self.assertEqual(len(ghosttickets.lines(ghosts, ACTIONS_BOT)), 4)
        self.assertEqual(len(trackeritems.lines(tracker, ACTIONS_BOT)), 4)
        self.assertEqual(len([e for e in markers.run_entries(runs, ACTIONS_BOT) if e["kind"] == "start"]), 5)
        self.assertEqual(len(markers.merged_entries(runs, ACTIONS_BOT)), 3)

    def test_two_jobs_with_their_counts_and_a_job_that_proposed_nothing(self):
        rows = {row["job"]: row for row in numbers()["jobs"]}
        self.assertEqual(rows["ideas-scout"], {"job": "ideas-scout", "proposed": 4, "started": 2, "merged": 1})
        self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 1, "merged": 1})
        self.assertEqual(rows["weekly-recap"], {"job": "weekly-recap", "proposed": 0, "started": 0, "merged": 0})
        self.assertEqual(set(rows), {"ideas-scout", "shift-doctor", "weekly-recap"}, "a ghost's or the lead's tickets are no job's")

    def test_most_proposed_first_and_the_totals(self):
        n = numbers()
        self.assertEqual([row["job"] for row in n["jobs"]], ["ideas-scout", "shift-doctor", "weekly-recap"])
        self.assertEqual(n["total"], {"proposed": 6, "started": 3, "merged": 2})
        self.assertEqual((n["days"], n["started_within_days"]), (14, 7))

    def started_for_42(self, *moments: datetime) -> int:
        """ideas-scout's `started` count when app#42 (its second item,
        proposed six days before NOW) has start lines at `moments` and no
        other ticket was started."""
        reviews, ghosts, _, _, _ = ledgers()
        starts = [said(markers.run_marker("start", "app", 42, "0", run=9300 + i), moment) for i, moment in enumerate(moments)]
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT), [],
                               markers.run_entries(starts, ACTIONS_BOT), [], NOW + timedelta(days=2), jobs_by_run=JOBS_BY_RUN)
        self.assertEqual(len(markers.run_entries(starts, ACTIONS_BOT)), len(moments), "every start line is one the reader takes")
        return n["jobs"][0]["started"]

    def test_the_seven_days_boundary(self):
        """Started within 7 days of the proposal: a start exactly 7 days
        after it counts, one a minute later does not, and a start before
        the proposal (an earlier run on the same issue) never does."""
        proposed = ago(days=6)
        self.assertEqual(self.started_for_42(proposed + timedelta(days=7)), 1, "exactly 7 days after: within")
        self.assertEqual(self.started_for_42(proposed + timedelta(days=7, minutes=1)), 0, "a minute past 7 days: too late")
        self.assertEqual(self.started_for_42(proposed - timedelta(minutes=1)), 0, "before the proposal: not its start")
        self.assertEqual(self.started_for_42(proposed - timedelta(hours=1), proposed + timedelta(days=7, hours=1)), 0,
                         "one start before and one after the window: neither counts")

    def test_a_run_no_record_names_is_said_so(self):
        reviews, ghosts, _, runs, _ = ledgers()
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT), [],
                               markers.run_entries(runs, ACTIONS_BOT), markers.merged_entries(runs, ACTIONS_BOT), NOW)
        self.assertEqual(n["jobs"], [{"job": retro.UNKNOWN_JOB, "proposed": 3, "started": 2, "merged": 1}])

    def test_a_tracker_key_names_its_run_job(self):
        """A run that wrote a Tracker line keyed `schedule/<job>/<run>/n` names
        the job of its request lines too, with no run name to read."""
        reviews, ghosts, tracker, runs, _ = ledgers()
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                               trackeritems.lines(tracker, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT), [], NOW)
        self.assertEqual({row["job"]: row["proposed"] for row in n["jobs"]}, {"ideas-scout": 4, "shift-doctor": 2})

    def test_nothing_after_now_counts(self):
        """The report is as of `now`: lines written after it (a new
        proposal, a start or a merge of a proposed ticket) leave every
        count as it was, so a retro computed late still says what was
        true at its cutoff."""
        reviews, ghosts, tracker, runs, copies = ledgers()
        later = NOW + timedelta(minutes=1)
        reviews.append(said(ghosttickets.request_comment(CONTROL, 502, 0, SCOUT_RUN, "schedule", [item("Make the parser stream")]), later))
        tracker.append(tracker_line(f"schedule/ideas-scout/{SCOUT_RUN}/9", "schedule:ideas-scout", later))
        tracker.append(tracker_line("finding/aaaabbbbccccdddd/20261222", "schedule:weekly-recap", later))
        # app#42 (proposed, started, never merged by NOW) merges a minute after it;
        # app#59 (started too late) and app#60 get more lines after it too.
        runs += [said(markers.merged_marker("app", 42, 142, SHA, 9400, "tick"), later),
                 said(markers.merged_marker("app", 59, 159, SHA, 9401, "tick"), later),
                 said(markers.run_marker("start", "app", 59, "0", run=9402), later),
                 # The scout's tracker item (proposed six days ago, its copy app#61 never started by NOW) starts a minute after it.
                 said(markers.run_marker("start", "app", 61, "0", run=9403), later)]
        copies[f"schedule/ideas-scout/{SCOUT_RUN}/4"] = ("app", 61, ago(days=6))
        self.assertEqual(len(ghosttickets.request_entries(reviews, ACTIONS_BOT)), 4, "the later request line is one the reader takes")
        self.assertEqual(len(trackeritems.lines(tracker, ACTIONS_BOT)), 6, "and so are the later tracker lines")
        self.assertEqual(len(markers.merged_entries(runs, ACTIONS_BOT)), 5, "and the later merges")
        self.assertEqual(len([e for e in markers.run_entries(runs, ACTIONS_BOT) if e["kind"] == "start"]), 7, "and the later starts")
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                               trackeritems.lines(tracker, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                               markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=("ideas-scout", "shift-doctor", "weekly-recap"),
                               jobs_by_run=JOBS_BY_RUN, copies=copies)
        self.assertEqual(n, numbers(), "lines after now change nothing")

    def test_a_tracker_key_after_now_names_no_job(self):
        """A run's job read from a Tracker key is as of `now` too: when the
        only line naming the scout's run 7001 is written after the cutoff,
        that run's request items stay with no known job, as they were at
        the cutoff."""
        reviews, ghosts, _, runs, _ = ledgers()
        later = [tracker_line(f"schedule/ideas-scout/{SCOUT_RUN}/4", "schedule:ideas-scout", NOW + timedelta(minutes=1))]
        self.assertEqual(len(trackeritems.lines(later, ACTIONS_BOT)), 1, "the later tracker line is one the reader takes")
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                               trackeritems.lines(later, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                               markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=("ideas-scout",))
        self.assertEqual(n["jobs"], [{"job": retro.UNKNOWN_JOB, "proposed": 3, "started": 2, "merged": 1},
                                     {"job": "ideas-scout", "proposed": 0, "started": 0, "merged": 0}])

    def test_a_ghost_tickets_line_after_now_ties_no_issue(self):
        """A proposal's issue is as of `now` too: when the only Ghost
        tickets line tying the scout's third item to app#43 is written after
        the cutoff, a start and a merge of app#43 before it do not count."""
        reviews, ghosts, _, runs, _ = ledgers()
        ghosts = [line for line in ghosts if "7001/3" not in line["body"]]
        ghosts.append(ghost_line(SCOUT_RUN, 3, 43, "start", NOW + timedelta(minutes=1)))
        runs += [said(markers.run_marker("start", "app", 43, "0", run=9500), ago(days=5)),
                 said(markers.merged_marker("app", 43, 143, SHA, 9501, "tick"), ago(days=3))]
        self.assertEqual(len(ghosttickets.lines(ghosts, ACTIONS_BOT)), 4, "the later ghost tickets line is one the reader takes")
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT), [],
                               markers.run_entries(runs, ACTIONS_BOT), markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs_by_run=JOBS_BY_RUN)
        self.assertEqual(n["jobs"], [{"job": "ideas-scout", "proposed": 3, "started": 2, "merged": 1}])

    def test_a_late_findings_line_makes_its_copy_late(self):
        """scripts/schedule.py `finding_copies`: a copy line written before
        the cutoff ties nothing while the Findings line naming its tracker
        item was written after it; the retro then counts app#60's start and
        merge for no proposal."""
        import schedule
        from agentlib import planetickets, schedroute
        item, project = "1" * 8 + "-1111-1111-1111-" + "1" * 12, "3" * 8 + "-3333-3333-3333-" + "3" * 12
        key = "finding/fedcba9876543210/20261218"
        refs = schedroute.finding_lines([said(schedroute.finding_line(key, "plane", item, "ticket 9", 1), NOW + timedelta(minutes=1))], ACTIONS_BOT)
        copy_lines = planetickets.lines([said(planetickets.comment("app", 60, item, project, "ticket 9", 1), ago(days=3))], ACTIONS_BOT)
        self.assertEqual((len(refs), len(copy_lines)), (1, 1), "every fixture line is one the readers take")
        copies = schedule.finding_copies(refs, copy_lines)
        self.assertEqual(copies, {key: ("app", 60, NOW + timedelta(minutes=1))})
        reviews, ghosts, tracker, runs, _ = ledgers()
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                               trackeritems.lines(tracker, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                               markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=("shift-doctor",), jobs_by_run=JOBS_BY_RUN, copies=copies)
        self.assertEqual({row["job"]: row for row in n["jobs"]}["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 0, "merged": 0})

    def test_a_copy_recorded_after_now_ties_no_issue(self):
        """A tracker item's GitHub copy counts only when recorded by `now`:
        the doctor's second finding mapped to app#60 (started and merged
        before the cutoff) by a copy recorded a minute after it counts as
        proposed only, and so does a copy with no time recorded."""
        reviews, ghosts, tracker, runs, copies = ledgers()
        key = "finding/fedcba9876543210/20261218"
        for late in (("app", 60, NOW + timedelta(minutes=1)), ("app", 60)):
            copies[key] = late
            n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                                   trackeritems.lines(tracker, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                                   markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=("shift-doctor",), jobs_by_run=JOBS_BY_RUN,
                                   copies=copies)
            rows = {row["job"]: row for row in n["jobs"]}
            self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 0, "merged": 0}, late)

    def test_a_copy_is_tied_from_when_both_its_lines_were_written(self):
        """scripts/schedule.py `finding_copies`, which the retro's copies
        come from: a finding's GitHub copy is the tracker item's first copy
        in the sources' ledgers, recorded at the later of its Findings line
        and that copy's line, so a copy filed after the cutoff stays out
        even when the finding was known before it."""
        import schedule
        from agentlib import planetickets, schedroute
        item, other, project = "1" * 8 + "-1111-1111-1111-" + "1" * 12, "2" * 8 + "-2222-2222-2222-" + "2" * 12, "3" * 8 + "-3333-3333-3333-" + "3" * 12
        known, late, none = "finding/fedcba9876543210/20261218", "finding/0123456789abcdef/20261215", "finding/aaaabbbbccccdddd/20261219"
        refs = schedroute.finding_lines([said(schedroute.finding_line(known, "plane", item, "ticket 9", 1), ago(days=4)),
                                         said(schedroute.finding_line(late, "plane", other, "ticket 8", 1), ago(days=7)),
                                         said(schedroute.finding_line(none, "plane", "4" * 8 + "-4444-4444-4444-" + "4" * 12, "ticket 7", 1), ago(days=2))],
                                        ACTIONS_BOT)
        copy_lines = planetickets.lines([said(planetickets.comment("app", 60, item, project, "ticket 9", 1), ago(days=3)),
                                         said(planetickets.comment("app", 66, item, project, "ticket 9", 1), ago(days=1)),
                                         said(planetickets.comment("app", 59, other, project, "ticket 8", 1), NOW + timedelta(minutes=1))],
                                        ACTIONS_BOT)
        self.assertEqual((len(refs), len(copy_lines)), (3, 3), "every fixture line is one the readers take")
        copies = schedule.finding_copies(refs, copy_lines)
        self.assertEqual(copies, {known: ("app", 60, ago(days=3)), late: ("app", 59, NOW + timedelta(minutes=1))}, "a finding with no copy has none")
        reviews, ghosts, tracker, runs, _ = ledgers()
        n = retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                               trackeritems.lines(tracker, ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                               markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=("shift-doctor",), jobs_by_run=JOBS_BY_RUN, copies=copies)
        self.assertEqual({row["job"]: row for row in n["jobs"]}["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 1, "merged": 1},
                         "app#60 counts; app#59's copy, recorded after the cutoff, ties nothing")

    def test_a_run_s_job_is_read_from_its_name(self):
        """scripts/schedule.py `jobs_by_run_name`, which the retro's
        jobs_by_run come from: a scheduled run's name is `schedule <id>`
        (.github/workflows/schedule.yml `run-name`, an event's or a late
        run's with its suffix); a work run's, a trial's or a missing name
        names no job."""
        import schedule
        runs = [{"id": SCOUT_RUN, "name": "Schedule", "display_title": "schedule ideas-scout"},
                {"id": DOCTOR_RUN, "name": "Schedule", "display_title": "schedule shift-doctor (event) (late)"},
                {"id": 7004, "name": "Schedule", "display_title": "schedule ideas-scout (trial)"},
                {"id": 7005, "name": "Work", "display_title": "work app#41"},
                {"id": 7006, "name": "Schedule", "display_title": ""}]
        self.assertEqual(schedule.jobs_by_run_name(runs), {SCOUT_RUN: "ideas-scout", DOCTOR_RUN: "shift-doctor"})

    def wired(self, gh, ledgers_read=True):
        """scripts/schedule.py `job_findings_numbers`, as `retro_numbers`
        calls it: the fixture ledgers' lines, and the Schedule workflow's
        runs from `gh`."""
        import types
        import schedule
        reviews, ghosts, tracker, runs, _ = ledgers()
        read = {"ghosts": ghosttickets.lines(ghosts, ACTIONS_BOT), "tracker": trackeritems.lines(tracker, ACTIONS_BOT),
                "refs": {}, "copies": []} if ledgers_read else None
        cfg = types.SimpleNamespace(org="acme", control_repo=CONTROL)
        return schedule.job_findings_numbers(cfg, gh, reviews, runs, read, NOW)

    def test_the_retro_reads_run_names_and_lists_every_enabled_job(self):
        import schedule

        class Runs:
            runs = [{"id": SCOUT_RUN, "display_title": "schedule ideas-scout"}, {"id": OLD_RUN, "display_title": "schedule ideas-scout (late)"}]

            def workflow_runs_since(self, org, repo, workflow, since):
                self.asked = (org, repo, workflow, since)
                return self.runs, True

        gh = Runs()
        n = self.wired(gh)
        self.assertEqual(gh.asked[:3], ("acme", CONTROL, "schedule.yml"))
        enabled = schedule.enabled_jobs()
        self.assertTrue(enabled, "the repository's own scheduled jobs are read")
        rows = {row["job"]: row for row in n["jobs"]}
        self.assertTrue(set(enabled) <= set(rows), "every enabled job is listed")
        self.assertEqual(rows["ideas-scout"]["proposed"], 4, "run 7001's three request items, by its name, and its tracker item")
        self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 0, "merged": 0}, "no copies given: proposed only")

    def test_unreadable_run_names_leave_the_job_to_tracker_lines(self):
        from agentlib.github import GitHubError

        class Down:
            runs = []

            def workflow_runs_since(self, *args):
                raise GitHubError(502, "GET", "runs", "bad gateway")

        rows = {row["job"]: row for row in self.wired(Down())["jobs"]}
        self.assertEqual(rows["ideas-scout"]["proposed"], 4, "run 7001's job still comes from its Tracker key")
        self.assertNotIn(retro.UNKNOWN_JOB, rows)

    def test_an_unreadable_ledger_leaves_the_block_out(self):
        self.assertIsNone(self.wired(object(), ledgers_read=False))

    def test_render_shows_the_block(self):
        text = retro.render(retro.compute([], [], {}, BOT, NOW, job_findings=numbers()))
        self.assertIn("Scheduled jobs' findings, the last 14 days (proposed; started by a ghost within 7 days; merged):", text)
        self.assertIn("- ideas-scout: 4 proposed, 2 started, 1 merged", text)
        self.assertIn("- shift-doctor: 2 proposed, 1 started, 1 merged", text)
        self.assertIn("- weekly-recap: 0 proposed, 0 started, 0 merged", text)

    def retro_of(self, extra_ghosts=(), extra_plane=(), second_finding_at=None):
        """scripts/schedule.py `retro_numbers`, the prepare job's own call,
        on the fixture ledgers (each served by its ledger's title, as
        runtime.ledger_comments reads it) and the Schedule runs' names, and
        the retro rendered from it."""
        import types
        from unittest import mock
        import schedule
        from agentlib import planetickets, planner, schedroute
        reviews, ghosts, tracker, runs, _ = ledgers()
        item1, item2, project = "1" * 8 + "-1111-1111-1111-" + "1" * 12, "2" * 8 + "-2222-2222-2222-" + "2" * 12, "3" * 8 + "-3333-3333-3333-" + "3" * 12
        findings = [said(schedroute.finding_line("finding/0123456789abcdef/20261215", "plane", item1, "ticket 8", 1), ago(days=7, hours=11)),
                    said(schedroute.finding_line("finding/fedcba9876543210/20261218", "plane", item2, "ticket 9", 1),
                         second_finding_at or ago(days=4))]
        plane = [said(planetickets.comment("app", 59, item1, project, "ticket 8", 1), ago(days=7, hours=11)),
                 said(planetickets.comment("app", 60, item2, project, "ticket 9", 1), ago(days=3, hours=23)), *extra_plane]
        by_title = {planner.RUNS_TITLE: runs, planner.REVIEWS_TITLE: reviews, ghosttickets.TITLE: ghosts + list(extra_ghosts),
                    trackeritems.TITLE: tracker, schedroute.FINDINGS_TITLE: findings, planetickets.TITLE: plane}

        def ledger_comments(gh, cfg, base, when=None, months=2, since=None, direct=False, *, strict=False):
            return list(by_title.get(base, []))

        class Runs:
            def workflow_runs_since(self, org, repo, workflow, since):
                return [{"id": SCOUT_RUN, "display_title": "schedule ideas-scout"}], True

        cfg = types.SimpleNamespace(org="acme", control_repo=CONTROL, bot_login=BOT, ghost_trials=False, plane=object(), linear=None,
                                    label=lambda name: name)
        with mock.patch.object(schedule.runtime, "ledger_comments", ledger_comments), \
                mock.patch.object(schedule, "doctor_github_cost", lambda cfg, gh: None), \
                mock.patch.object(schedule, "canary_numbers", lambda cfg, gh, now: {}):
            numbers_ = schedule.retro_numbers(cfg, Runs(), "/nonexistent", [], NOW)
        return {row["job"]: row for row in numbers_["job_findings"]["jobs"]}, retro.render(numbers_)

    def test_the_prepare_job_s_retro_shows_the_block(self):
        """The narrowed Done when: from fixture ledgers, the retro the
        prepare job computes lists the two jobs with their proposed, started
        and merged counts, and its rendered text carries the block."""
        import schedule
        rows, text = self.retro_of()
        self.assertEqual(rows["ideas-scout"], {"job": "ideas-scout", "proposed": 4, "started": 2, "merged": 1})
        self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 1, "merged": 1},
                         "app#60 is the second finding's copy; app#59's start came too late")
        for job in schedule.enabled_jobs():
            self.assertIn(job, rows, "every enabled job is listed")
        self.assertIn("Scheduled jobs' findings, the last 14 days (proposed; started by a ghost within 7 days; merged):", text)
        self.assertIn("- ideas-scout: 4 proposed, 2 started, 1 merged", text)
        self.assertIn("- shift-doctor: 2 proposed, 1 started, 1 merged", text)

    def test_a_late_line_cannot_replace_a_known_mapping(self):
        """The Ghost tickets reader keeps a key's first line, but replaces a
        held proposal's with what the tick decided later (ghosttickets.lines,
        HELD_RULES). A `never, rule=stale` line for the scout's second item
        (app#42, held by the switch and started five days later) written
        after the cutoff must not take app#42 away: the ledger is read as
        of the cutoff first. And a Plane copy recorded after the cutoff,
        tying the doctor's first finding to app#41 (started and merged
        before it), ties nothing."""
        block = {"kind": "fix", "max_changed_lines": 300, "paths": [], "size": 30, "title": f"Ticket {SCOUT_RUN}/2", "source": "schedule",
                 "ghost": "", "role": "", "session": "", "where": ""}
        late = said(ghosttickets.comment(ghosttickets.key(SCOUT_RUN, "schedule", 2), "app", 0, "never", "stale", (CONTROL, 500), 0, 9000, block, "a note"),
                    NOW + timedelta(minutes=1))
        replaced = ghosttickets.lines(ledgers()[1] + [late], ACTIONS_BOT)
        self.assertEqual([(line["issue"], line["outcome"]) for line in replaced if line["key"] == ghosttickets.key(SCOUT_RUN, "schedule", 2)], [(0, "never")],
                         "read whole, the late line replaces the first one")
        from agentlib import planetickets
        item1, project = "1" * 8 + "-1111-1111-1111-" + "1" * 12, "3" * 8 + "-3333-3333-3333-" + "3" * 12
        late_copy = said(planetickets.comment("app", 41, item1, project, "ticket 8", 1), NOW + timedelta(minutes=1))
        self.assertEqual(len(planetickets.lines([late_copy], ACTIONS_BOT)), 1, "the late copy line is one the reader takes")
        rows, _ = self.retro_of(extra_ghosts=[late], extra_plane=[late_copy])
        self.assertEqual(rows["ideas-scout"], {"job": "ideas-scout", "proposed": 4, "started": 2, "merged": 1}, "app#42's start still counts")
        self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 1, "merged": 1}, "app#41's activity is no finding's")

    def test_a_finding_recorded_after_the_cutoff_ties_no_issue(self):
        """The Tracker-to-GitHub mapping must be valid at the cutoff, not only
        the activity: when the Findings line naming the doctor's second
        finding's tracker item is written after the cutoff, its Plane copy
        (app#60, recorded before it, started and merged before it) ties
        nothing, and the doctor's two findings count as proposed only."""
        rows, text = self.retro_of(second_finding_at=NOW + timedelta(minutes=1))
        self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 0, "merged": 0})
        self.assertEqual(rows["ideas-scout"], {"job": "ideas-scout", "proposed": 4, "started": 2, "merged": 1}, "the scout's are unchanged")
        self.assertIn("- shift-doctor: 2 proposed, 0 started, 0 merged", text)

    def test_as_of_keeps_what_the_ledger_held_at_the_cutoff(self):
        """scripts/schedule.py `as_of`, which every ledger of the block passes
        before its reader: a comment written at or before the cutoff stays, one
        written a second after it goes, and so does one whose time cannot be read."""
        import schedule
        at, late = said("at the cutoff", NOW), said("a second later", NOW + timedelta(seconds=1))
        kept = schedule.as_of([said("a day before", ago(days=1)), at, late, {"body": "no time"}, dict(at, created_at="not a time")], NOW)
        self.assertEqual([c["body"] for c in kept], ["a day before", "at the cutoff"])

    def test_an_unreadable_findings_ledger_leaves_only_the_block_out(self):
        """scripts/schedule.py `retro_numbers`: when the Findings ledger
        cannot be read, the prepare job's retro still comes, without the
        scheduled jobs' block, rather than failing whole."""
        import types
        from unittest import mock
        import schedule
        from agentlib import planner, schedroute
        from agentlib.github import GitHubError
        reviews, ghosts, tracker, runs, _ = ledgers()
        by_title = {planner.RUNS_TITLE: runs, planner.REVIEWS_TITLE: reviews, ghosttickets.TITLE: ghosts, trackeritems.TITLE: tracker}

        def ledger_comments(gh, cfg, base, when=None, months=2, since=None, direct=False, *, strict=False):
            if base == schedroute.FINDINGS_TITLE:
                raise GitHubError(502, "GET", "issues", "bad gateway")
            return list(by_title.get(base, []))

        cfg = types.SimpleNamespace(org="acme", control_repo=CONTROL, bot_login=BOT, ghost_trials=False, plane=None, linear=None,
                                    label=lambda name: name)
        with mock.patch.object(schedule.runtime, "ledger_comments", ledger_comments), \
                mock.patch.object(schedule, "doctor_github_cost", lambda cfg, gh: None), \
                mock.patch.object(schedule, "canary_numbers", lambda cfg, gh, now: {}):
            numbers_ = schedule.retro_numbers(cfg, object(), "/nonexistent", [], NOW)
        self.assertIsNone(numbers_["job_findings"])
        self.assertNotIn("Scheduled jobs' findings", retro.render(numbers_))

    def test_a_linear_copy_ties_a_finding_when_linear_is_the_tracker(self):
        """scripts/schedule.py `retro_numbers` reads the copy ledger of each
        tracker the business has (trackers.SOURCES with settings): with
        Linear and no Plane, the doctor's second finding's Linear copy (app#60)
        ties it, and the Plane ledger is not read at all."""
        import types
        from unittest import mock
        import schedule
        from agentlib import planetickets, planner, schedroute, trackers
        reviews, ghosts, tracker, runs, _ = ledgers()
        item2, team = "2" * 8 + "-2222-2222-2222-" + "2" * 12, "3" * 8 + "-3333-3333-3333-" + "3" * 12
        findings = [said(schedroute.finding_line("finding/fedcba9876543210/20261218", "linear", item2, "ENG-9", 1), ago(days=4))]
        linear = [said(trackers.LINEAR.comment("app", 60, item2, team, "ENG-9", 1), ago(days=3, hours=23))]
        self.assertEqual((len(schedroute.finding_lines(findings, ACTIONS_BOT)), len(trackers.LINEAR.lines(linear, ACTIONS_BOT))), (1, 1),
                         "every fixture line is one the readers take")
        by_title = {planner.RUNS_TITLE: runs, planner.REVIEWS_TITLE: reviews, ghosttickets.TITLE: ghosts, trackeritems.TITLE: tracker,
                    schedroute.FINDINGS_TITLE: findings, trackers.LINEAR.title: linear}
        asked = []

        def ledger_comments(gh, cfg, base, when=None, months=2, since=None, direct=False, *, strict=False):
            asked.append(base)
            return list(by_title.get(base, []))

        class Runs:
            def workflow_runs_since(self, org, repo, workflow, since):
                return [{"id": SCOUT_RUN, "display_title": "schedule ideas-scout"}], True

        cfg = types.SimpleNamespace(org="acme", control_repo=CONTROL, bot_login=BOT, ghost_trials=False, plane=None, linear=object(),
                                    label=lambda name: name)
        with mock.patch.object(schedule.runtime, "ledger_comments", ledger_comments), \
                mock.patch.object(schedule, "doctor_github_cost", lambda cfg, gh: None), \
                mock.patch.object(schedule, "canary_numbers", lambda cfg, gh, now: {}):
            numbers_ = schedule.retro_numbers(cfg, Runs(), "/nonexistent", [], NOW)
        rows = {row["job"]: row for row in numbers_["job_findings"]["jobs"]}
        self.assertEqual(rows["shift-doctor"], {"job": "shift-doctor", "proposed": 2, "started": 1, "merged": 1}, "app#60 through its Linear copy")
        self.assertIn(trackers.LINEAR.title, asked)
        self.assertNotIn(planetickets.TITLE, asked, "no Plane in this business: its ledger is not read")

    def test_render_without_the_numbers_has_no_block(self):
        self.assertNotIn("Scheduled jobs' findings", retro.render(retro.compute([], [], {}, BOT, NOW)), "a retro from before it")


if __name__ == "__main__":
    unittest.main()
