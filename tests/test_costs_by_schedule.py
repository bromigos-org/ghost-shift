"""The digest "Model costs and quality" by scheduled job (control#5399,
ticket 4585; docs/schedules.md, "Model costs and quality"): each scheduled
job's model calls by its name, how many of the scheduled jobs' calls carry
no job name, and which jobs the Claude subscription paid for.

The usage here has the shape of the broker's answer to
`POST /v1/traces/costs` (broker/tracesread.py `aggregate`: every dimension's
rows `{name, calls, input_tokens, ...}`, a call with no tag counted under
"unknown"); `schedule_plans` is the per-job plan count the ready patch for
broker/tracesread.py adds (control#5399's pull request, OUT/ready-patch.md).
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import costs  # noqa: E402


def row(name, calls, tokens_in=1000, tokens_out=100, usd=0.0):
    return {"name": name, "calls": calls, "input_tokens": tokens_in, "output_tokens": tokens_out, "cache_read_tokens": 0, "api_equivalent_usd": usd}


def usage(schedule, workflow, schedule_plans=None, total=None):
    data = {
        "schema": 1, "window": {"days": 7, "until": "2026-12-23T06:40:00Z"},
        "totals": row("", total if total is not None else sum(r["calls"] for r in workflow)),
        "by": {"plan": [row("claude-max", 900)], "model": [], "workflow": workflow, "ghost": [], "project": [], "family": [], "schedule": schedule},
        "per_day": [], "tickets": [],
        "coverage": {"generations": 1000, "no_ticket": 0, "no_family": 0, "unpriced_models": []},
    }
    if schedule_plans is not None:
        data["schedule_plans"] = schedule_plans
    return data


# 900 calls of work runs (no schedule: the broker counts them under "unknown")
# and 30 of scheduled jobs, all carrying their job's name.
WORK_AND_JOBS = usage(
    schedule=[row("unknown", 900), row("competitor-watch", 20), row("tool-coverage", 7), row("founders-brief", 3)],
    workflow=[row("work", 880), row("review", 20), row("schedule", 30)])


class ByScheduledJob(unittest.TestCase):
    def note(self, data):
        return costs.render(data, {}, 0, "Bromigos")[2]

    def test_each_job_is_listed_by_name_and_work_runs_are_not_a_job(self):
        note = self.note(WORK_AND_JOBS)
        self.assertIn("| Scheduled job | Calls |", note)
        for name, calls in (("competitor-watch", 20), ("tool-coverage", 7), ("founders-brief", 3)):
            self.assertIn(f"| {name} | {calls:,} |", note)
        table = note.split("| Scheduled job |", 1)[1].split("\n\n", 1)[0]
        self.assertNotIn("unknown", table, "the work, review and lead runs' calls are no scheduled job")
        self.assertIn("900 calls came from work, review and lead runs, not a scheduled job", note)

    def test_no_job_name_is_counted_from_the_workflow(self):
        # 30 scheduled-job calls in all, 22 named: 8 lost their job's name.
        data = usage(schedule=[row("unknown", 908), row("competitor-watch", 20), row("tool-coverage", 2)],
                     workflow=[row("work", 900), row("schedule", 30)])
        head, coverage, note = costs.render(data, {}, 0, "Bromigos")
        self.assertIn("8 scheduled jobs' calls without a job name", coverage)
        self.assertIn("8 scheduled jobs' calls without a job name", note)

    def test_no_job_name_is_zero_when_every_call_names_its_job(self):
        self.assertIn("0 scheduled jobs' calls without a job name", costs.render(WORK_AND_JOBS, {}, 0, "Bromigos")[1])

    def test_no_job_name_when_no_call_names_a_job(self):
        # The page of 22 December 2026: every call under schedule "unknown".
        data = usage(schedule=[row("unknown", 1000)], workflow=[row("work", 970), row("schedule", 30)])
        head, coverage, note = costs.render(data, {}, 0, "Bromigos")
        self.assertIn("30 scheduled jobs' calls without a job name", coverage)
        self.assertNotIn("| Scheduled job |", note, "no named job: no table")

    def test_the_claude_subscription_s_jobs_are_named(self):
        plans = [{"schedule": "competitor-watch", "plan": "claude-max", "calls": 20, "tokens": 22000},
                 {"schedule": "tool-coverage", "plan": "claude-max", "calls": 5, "tokens": 5500},
                 {"schedule": "tool-coverage", "plan": "lab", "calls": 2, "tokens": 2200},
                 {"schedule": "founders-brief", "plan": "claude-max", "calls": 3, "tokens": 3300}]
        note = self.note(dict(WORK_AND_JOBS, schedule_plans=plans))
        self.assertIn("| tool-coverage | 7 | 1,100 | claude-max 5, lab 2 |", note)
        self.assertIn("On the Claude subscription (claude-max): competitor-watch, tool-coverage, founders-brief.", note)

    def test_no_job_on_the_claude_subscription_says_so_only_when_every_call_is_counted(self):
        plans = [{"schedule": "competitor-watch", "plan": "lab", "calls": 20, "tokens": 22000},
                 {"schedule": "tool-coverage", "plan": "lab", "calls": 7, "tokens": 7700},
                 {"schedule": "founders-brief", "plan": "chatgpt", "calls": 3, "tokens": 3300}]
        note = self.note(dict(WORK_AND_JOBS, schedule_plans=plans))
        self.assertIn("No scheduled job used the Claude subscription (claude-max).", note)
        self.assertNotIn("Incomplete", note)

    def test_a_partial_plan_count_never_says_no_job_is_on_the_claude_subscription(self):
        # Only competitor-watch's plan is counted: the other two jobs' 10 calls could be Claude's.
        partial = [{"schedule": "competitor-watch", "plan": "lab", "calls": 20, "tokens": 22000}]
        note = self.note(dict(WORK_AND_JOBS, schedule_plans=partial))
        self.assertNotIn("No scheduled job used the Claude subscription", note)
        self.assertIn("No named scheduled job is counted on the Claude subscription (claude-max). Incomplete:", note)
        # Calls of scheduled jobs with no name (counted by the broker under "unknown") make it incomplete too.
        unnamed = partial + [{"schedule": "tool-coverage", "plan": "lab", "calls": 7}, {"schedule": "founders-brief", "plan": "lab", "calls": 3},
                             {"schedule": "unknown", "plan": "claude-max", "calls": 2}]
        note = self.note(dict(WORK_AND_JOBS, schedule_plans=unnamed))
        self.assertIn("Incomplete:", note)
        self.assertNotIn("No scheduled job used the Claude subscription", note)
        # A named Claude job is listed, and still marked incomplete while others are not counted.
        claude = [{"schedule": "competitor-watch", "plan": "claude-max", "calls": 20}]
        self.assertIn("On the Claude subscription (claude-max): competitor-watch. Incomplete:", self.note(dict(WORK_AND_JOBS, schedule_plans=claude)))

    def test_without_the_broker_s_plan_count_the_plans_are_not_guessed(self):
        note = self.note(WORK_AND_JOBS)
        self.assertIn("| competitor-watch | 20 | 1,100 | not counted |", note)
        self.assertNotIn("On the Claude subscription", note)
        self.assertNotIn("No scheduled job used", note)

    def test_odd_plan_rows_are_left_out(self):
        plans = [{"schedule": "competitor-watch", "plan": "claude-max", "calls": "20"}, "x", {"schedule": 5, "plan": "lab", "calls": 1},
                 {"schedule": "tool-coverage", "plan": "lab", "calls": True}, {"schedule": "founders-brief", "plan": "lab", "calls": 3, "tokens": 30}]
        note = self.note(dict(WORK_AND_JOBS, schedule_plans=plans))
        self.assertIn("| competitor-watch | 20 | 1,100 | – |", note)
        self.assertIn("| founders-brief | 3 | 1,100 | lab 3 |", note)
        self.assertIn("No named scheduled job is counted on the Claude subscription (claude-max). Incomplete:", note)

    def test_no_job_name_cannot_be_counted_when_the_workflow_counts_are_missing_or_do_not_add_up(self):
        named = [row("unknown", 900), row("competitor-watch", 20)]
        for workflow, total in (([], 930),                                        # no workflow rows at all
                                ([row("work", 900)], 930),                        # no `schedule` row, 30 calls unaccounted for
                                ([row("work", 900), row("schedule", 10)], 910),   # more named jobs' calls than the workflow's
                                ([row("work", 900), row("schedule", "30")], 930)):  # a count that is not a number
            data = usage(schedule=named, workflow=workflow, total=total)
            if not workflow:
                del data["by"]["workflow"]
            coverage = costs.render(data, {}, 0, "Bromigos")[1]
            self.assertIn("the scheduled jobs' calls without a job name could not be counted", coverage, workflow)
            self.assertNotIn("0 scheduled jobs' calls without a job name", coverage)
        plans = [{"schedule": "competitor-watch", "plan": "lab", "calls": 20}]
        note = costs.render(dict(usage(schedule=named, workflow=[row("work", 900)], total=930), schedule_plans=plans), {}, 0, "Bromigos")[2]
        self.assertNotIn("No scheduled job used the Claude subscription", note, "unknown coverage is never complete")

    def test_a_long_jobs_table_shrinks_and_says_so_and_the_claude_jobs_stay(self):
        jobs = [row(f"job-{n:02d}", 100 - n) for n in range(60)]
        plans = [{"schedule": r["name"], "plan": "claude-max" if n < 3 else "lab", "calls": r["calls"]} for n, r in enumerate(jobs)]
        data = dict(usage(schedule=[row("unknown", 900)] + jobs, workflow=[row("work", 900), row("schedule", sum(r["calls"] for r in jobs))]),
                    schedule_plans=plans)
        note = costs.render(data, {}, 0, "Bromigos", room=1500)[2]
        self.assertLessEqual(len(note), 1500)
        self.assertIn("On the Claude subscription (claude-max): job-00, job-01, job-02.", note)
        self.assertRegex(note, r"\d+ more scheduled jobs not shown here for room \([\d,]+ calls\)\.")
        shown = note.count("| job-")
        hidden = int(note.split(" more scheduled jobs not shown")[0].rsplit("\n", 1)[-1])
        self.assertEqual(shown + hidden, 60, "every job is either shown or counted")
        self.assertIn("0 scheduled jobs' calls without a job name", note)

    def test_no_job_name_cannot_be_counted_when_calls_have_no_workflow(self):
        # 10 calls lost every tag: the broker counts them under workflow "unknown" and schedule "unknown".
        # They could be scheduled jobs' calls, so the count of unnamed job calls is not known, never 0.
        data = usage(schedule=[row("unknown", 910), row("competitor-watch", 20)],
                     workflow=[row("work", 900), row("schedule", 20), row("unknown", 10)], total=930)
        coverage = costs.render(data, {}, 0, "Bromigos")[1]
        self.assertIn("the scheduled jobs' calls without a job name could not be counted", coverage)
        self.assertNotIn("0 scheduled jobs' calls without a job name", coverage)
        plans = [{"schedule": "competitor-watch", "plan": "lab", "calls": 20}]
        note = costs.render(dict(data, schedule_plans=plans), {}, 0, "Bromigos")[2]
        self.assertNotIn("No scheduled job used the Claude subscription", note)
        self.assertIn("Incomplete:", note)

    def test_plan_rows_must_match_the_jobs_counts_before_no_job_is_said_to_be_on_claude(self):
        every = [{"schedule": "competitor-watch", "plan": "lab", "calls": 20}, {"schedule": "tool-coverage", "plan": "lab", "calls": 7},
                 {"schedule": "founders-brief", "plan": "lab", "calls": 3}]
        self.assertIn("No scheduled job used the Claude subscription (claude-max).", self.note(dict(WORK_AND_JOBS, schedule_plans=every)))
        for odd in ([{"schedule": "tool-coverage", "plan": " ", "calls": 7}],          # a blank plan's 7 calls are not counted
                    [{"schedule": "mission-control", "plan": "lab", "calls": 4}],     # a job the jobs' counts do not have
                    [{"schedule": "founders-brief", "plan": "", "calls": 1}]):        # a blank plan name
            plans = [p for p in every if p["schedule"] != odd[0]["schedule"]] + odd if odd[0]["schedule"] == "tool-coverage" else every + odd
            note = self.note(dict(WORK_AND_JOBS, schedule_plans=plans))
            self.assertNotIn("No scheduled job used the Claude subscription", note, odd)
            self.assertIn("Incomplete:", note, odd)
        self.assertNotIn("| tool-coverage | 7 | 1,100 |  7", self.note(dict(WORK_AND_JOBS, schedule_plans=[{"schedule": "tool-coverage", "plan": " ", "calls": 7}])),
                         "a blank plan is never shown as a plan")

    def test_a_long_claude_list_keeps_its_warning_and_the_coverage_whole(self):
        jobs = [row(f"a-scheduled-job-with-a-long-name-{n:03d}", 10) for n in range(120)]
        plans = [{"schedule": r["name"], "plan": "claude-max", "calls": 10} for r in jobs]
        # 5 calls of scheduled jobs have no name: the list is incomplete and must say so.
        data = dict(usage(schedule=[row("unknown", 905)] + jobs, workflow=[row("work", 900), row("schedule", 1205)]), schedule_plans=plans)
        head, coverage, note = costs.render(data, {}, 0, "Bromigos", room=2000)
        self.assertLessEqual(len(note), 2000)
        self.assertIn(coverage, note, "the coverage line is never cut")
        self.assertIn("5 scheduled jobs' calls without a job name", note)
        self.assertIn("so jobs may be missing from this.", note, "the warning is never cut")
        claude = note.split("On the Claude subscription (claude-max): ", 1)[1].split("\n", 1)[0]
        self.assertTrue(claude.startswith("120 jobs"), claude[:80])
        named = claude.count("a-scheduled-job-with-a-long-name-")
        if named:
            self.assertIn(f"and {120 - named:,} more jobs not named here for room.", claude)
        else:
            self.assertIn("120 jobs, not named here for room.", claude)

    def test_the_jobs_table_stays_when_the_note_is_short_of_room(self):
        many = [row(f"x-{n}", n + 1, 10_000 * n, 1_000) for n in range(40)]
        data = dict(WORK_AND_JOBS, by=dict(WORK_AND_JOBS["by"], model=many, ghost=many, project=many))
        note = costs.render(data, {}, 0, "Bromigos", room=1800)[2]
        self.assertLessEqual(len(note), 1800)
        self.assertIn("| Scheduled job |", note)
        self.assertNotIn("| Ghost |", note)


if __name__ == "__main__":
    unittest.main()
