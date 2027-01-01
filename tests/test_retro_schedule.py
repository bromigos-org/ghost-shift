"""The retro schedule block: the weekly retro's per-job count of the tickets
a scheduled job proposed, how many a ghost started within seven days of the
proposal, and how many merged (scripts/agentlib/retro.py `job_findings` and
`render`; docs/schedules.md "The retro"; control#5372, control#6965).

Two fixture jobs: `ideas-scout` proposed two tickets, one started three days
after the proposal and one started eight days after it (too late to count);
`weekly-recap` proposed nothing and still has its row, all zeros.

The fixture ledgers are written by the engine's own writers
(ghosttickets.request_comment and comment, markers.run_marker and
merged_marker) and read back by its own readers, so a line the real ledgers
would not hold is not here either.

    python3 -m unittest discover -s tests -p test_retro_schedule.py
    pytest -k retro_schedule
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
PROPOSED = NOW - timedelta(days=10)
SHA = "b" * 40
CONTROL = "agents"
BOT = "acme-agents[bot]"
SCOUT_RUN = 7101
JOBS = ("ideas-scout", "weekly-recap")


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def said(body: str, at: datetime) -> dict:
    return {"user": {"login": ACTIONS_BOT}, "body": body, "created_at": iso(at), "updated_at": iso(at)}


def item(title: str) -> dict:
    return {"title": title, "why": "The parser stops one line early when a file has no newline at the end.", "kind": "fix", "repo": "app",
            "acceptance": "A file without a final newline parses all its lines.", "size": 30, "evidence": ["src/parser.py:41"],
            "what": "The parser reads the files people upload.", "if_accepted": "A ghost fixes the parser and adds a test for it.",
            "if_declined": "Files without a final newline keep losing a line.", "risk": "Small: about 30 lines, low risk."}


def filed(n: int, issue: int) -> dict:
    """The Ghost tickets line that ties the scout's n-th item to app#issue."""
    block = {"kind": "fix", "max_changed_lines": 300, "paths": [], "size": 30, "title": f"Ticket {n}", "source": "schedule",
             "ghost": "", "role": "", "session": "", "where": "github"}
    return said(ghosttickets.comment(ghosttickets.key(SCOUT_RUN, "schedule", n), "app", issue, "start", "ok", (CONTROL, 600), 0, 9000,
                                     block, "a note"), PROPOSED + timedelta(minutes=5))


def started(issue: int, at: datetime, run: int) -> dict:
    return said(markers.run_marker("start", "app", issue, markers.epoch_of(at), run=run), at)


def block(late_start_days: float = 8, jobs=JOBS):
    """The block's numbers, computed by retro.job_findings from the ledger
    lines: app#81 started 3 days after the proposal and merged; app#82
    started `late_start_days` after it and merged. `jobs`: the configured jobs."""
    reviews = [said(ghosttickets.request_comment(CONTROL, 600, 0, SCOUT_RUN, "schedule",
                                                 [item("Stop the parser from dropping a last line"), item("Speed up the parser's reads")]),
                    PROPOSED)]
    ghosts = [filed(1, 81), filed(2, 82)]
    runs = [
        started(81, PROPOSED + timedelta(days=3), 9301),
        said(markers.merged_marker("app", 81, 181, SHA, 9302, "tick"), PROPOSED + timedelta(days=4)),
        started(82, PROPOSED + timedelta(days=late_start_days), 9303),
        said(markers.merged_marker("app", 82, 182, SHA, 9304, "tick"), PROPOSED + timedelta(days=late_start_days, hours=2)),
    ]
    return retro.job_findings(ghosttickets.request_entries(reviews, ACTIONS_BOT), ghosttickets.lines(ghosts, ACTIONS_BOT),
                              trackeritems.lines([], ACTIONS_BOT), markers.run_entries(runs, ACTIONS_BOT),
                              markers.merged_entries(runs, ACTIONS_BOT), NOW, jobs=jobs, jobs_by_run={SCOUT_RUN: "ideas-scout"})


class RetroScheduleBlock(unittest.TestCase):
    def test_retro_schedule_fixture_ledgers_read_back_whole(self):
        """Nothing in the fixture is dropped as malformed by the engine's
        readers, so the counts below are the block's own."""
        n = block()
        self.assertEqual(n["total"]["proposed"], 2)
        self.assertEqual((n["days"], n["started_within_days"]), (14, 7))

    def test_retro_schedule_counts_a_start_within_seven_days_and_not_a_later_one(self):
        rows = {row["job"]: row for row in block()["jobs"]}
        self.assertEqual(rows["ideas-scout"], {"job": "ideas-scout", "proposed": 2, "started": 1, "merged": 2},
                         "app#81 (3 days) counts as started; app#82 (8 days) does not, though both merged")

    def test_retro_schedule_seven_days_exactly_still_counts(self):
        rows = {row["job"]: row for row in block(late_start_days=7)["jobs"]}
        self.assertEqual(rows["ideas-scout"]["started"], 2)
        rows = {row["job"]: row for row in block(late_start_days=7.01)["jobs"]}
        self.assertEqual(rows["ideas-scout"]["started"], 1)

    def test_retro_schedule_job_with_no_proposals_has_a_zero_row(self):
        n = block()
        self.assertEqual([row["job"] for row in n["jobs"]], ["ideas-scout", "weekly-recap"])
        self.assertEqual(n["jobs"][1], {"job": "weekly-recap", "proposed": 0, "started": 0, "merged": 0})
        self.assertEqual(n["total"], {"proposed": 2, "started": 1, "merged": 2})

    def test_retro_schedule_render_shows_the_started_count_and_the_empty_row(self):
        text = retro.render(retro.compute([], [], {}, BOT, NOW, job_findings=block()))
        self.assertIn("Scheduled jobs' findings, the last 14 days (proposed; started by a ghost within 7 days; merged):", text)
        self.assertIn("- ideas-scout: 2 proposed, 1 started, 2 merged", text)
        self.assertIn("- weekly-recap: 0 proposed, 0 started, 0 merged", text)

    def test_retro_schedule_render_follows_the_counting_not_the_fixture(self):
        """The rendered lines come from job_findings' counts of the ledger
        lines, not from numbers the fixture states: moving app#82's start
        inside the seven days changes the rendered count, and the zero row
        is there only because the job is configured, not because a ledger
        line names it."""
        def rendered(**kwargs) -> str:
            return retro.render(retro.compute([], [], {}, BOT, NOW, job_findings=block(**kwargs)))

        late, in_time = rendered(late_start_days=8), rendered(late_start_days=6)
        self.assertIn("- ideas-scout: 2 proposed, 1 started, 2 merged", late)
        self.assertNotIn("- ideas-scout: 2 proposed, 2 started, 2 merged", late)
        self.assertIn("- ideas-scout: 2 proposed, 2 started, 2 merged", in_time)
        self.assertNotIn("- ideas-scout: 2 proposed, 1 started, 2 merged", in_time)
        unlisted = rendered(jobs=("ideas-scout",))
        self.assertIn("- ideas-scout: 2 proposed, 1 started, 2 merged", unlisted)
        self.assertNotIn("weekly-recap", unlisted, "no ledger line names weekly-recap: its row comes from the configured jobs alone")


if __name__ == "__main__":
    unittest.main()
