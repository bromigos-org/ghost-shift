"""Exercise the scheduled doctor's monthly Copilot ticket plan offline."""

import contextlib
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch, seal

from test_copilot_shared_notices import lab_reading

import schedule
import fake_github  # noqa: E402
from agentlib import config, doctor, schedules


ROOT = Path(__file__).resolve().parents[1]
COMPANIES = (("bromigos", "agents"), ("northwind", "northwind-control"))


def uneven_reading(bromigos, northwind, other):
    # The same normalized /v1/observe shape as lab_reading, with each
    # company's and a third key's copilot-* credits set apart, so no single
    # company, nor both companies without the third key, reach a threshold.
    rows = [
        ("copilot-gpt-6.2-sol", "bromigos-review", bromigos),
        ("copilot-claude-sonnet-5.5", "northwind-schedules", northwind),
        ("copilot-claude-sonnet-5.5", "builders-ci", other),
        ("gpt-6.2-sol", "northwind-review", 20000),
    ]
    return {"schema": 1, "results": {"copilot_credits_month": {"status": "ok", "series": [
        {"labels": {"requested_model": route, "api_key_alias": alias}, "value": value}
        for route, alias, value in rows
    ]}}}


# The fields plan_doctor reads (name, id, may_file, repos, visibility), as
# schedules/shift-doctor.md sets them in this business.
DOCTOR_JOB = """---
name: Shift doctor
purpose: "Checks the system's own health every hour"
category: doctor
when: hourly :20
kind: doctor
tools: [github-read, lab-read]
may_file: 4
repos: any
visibility: any
ghost_role: shift_doctor
---
Write the opening of this hour's shift doctor digest from `findings.md`.
"""


class CopilotNoticePlanner(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inputs = self.root / "prepared" / "doctor"
        self.inputs.mkdir(parents=True)
        self.archive = self.root / "doctor-tar" / "schedule-in.tar"
        self.archive.parent.mkdir()
        self.output = self.root / "schedule-file" / "doctor.json"
        # The test's own doctor job, not this business's schedules/shift-doctor.md:
        # a copy made for another business (tests/make_copy.py) has no shift
        # doctor, and the suite must pass there too (docs/new-business.md).
        self.job = schedules.parse("shift-doctor", DOCTOR_JOB)
        # A business of the fixtures, not this repository's own business.yml: a copy's scope may leave out a
        # repository named as these tests name theirs (tests/make_copy.py).
        self.config = fake_github.cfg()
        # Each repository's issues, open and closed, as GitHub's REST list
        # gives them (GET /repos/{owner}/{repo}/issues, API version
        # 2022-11-28, read 2026-12-16; GitHub.issues at
        # scripts/agentlib/github.py:1022 drops pull requests). A notice the
        # tests file lands here, so a later run sees it as GitHub would.
        self.issues = {}

    def plan(self, company, repo, date, credits, state=None, lab=None, tracker=None):
        month = date[:7]
        taken_at = f"{date}T12:00:00Z"
        # Exercise the repository-ticket path, including its saved-reference guard.
        cfg = replace(self.config, org=company, control_repo=repo, control_repo_mode="gated",
                      plane=getattr(tracker, "plane", None), linear=getattr(tracker, "linear", None))
        schedule.write_json(str(self.inputs / "github.json"), {
            "checks": ["copilot"], "control_repo": repo, "taken_at": taken_at,
            "copilot": {"on": True, "month": month, "plan_credits": 20000,
                        "engine_keys": [f"{company}-"]},
        })
        schedule.write_json(str(self.inputs / "state.json"), {"state": state or {}})
        schedule.handoff.pack(str(self.inputs.parent), str(self.archive))
        env = {
            "RUNNER_TEMP": str(self.root),
            "IN_SHA256": schedule.handoff.sha256(str(self.archive)),
            "GITHUB_OUTPUT": str(self.root / "outputs"),
            "DOCTOR_MODE": "act",
            "LAB_NUMBERS": schedule.doctor_steps.pack_lab(lab or lab_reading(credits)) if lab or credits is not None else "",
        }

        # Inject normalized read results at the client boundary. The shapes
        # come from GitHub.org_repos and runtime.labelled_issues
        # (scripts/agentlib/runtime.py:183). The issue list holds what the
        # tests filed; plan_doctor asks for open issues only, as GitHub's
        # `state=open` list returns no closed issue.
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(schedule.runtime, "now", return_value=doctor.parse_time(taken_at)),
            patch.object(schedule.runtime, "github_from_env", autospec=True) as client,
            patch.object(schedule.runtime, "labelled_issues", autospec=True) as issues,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            gh = client.return_value

            def org_repos(org):
                self.assertEqual(org, company)
                return [{"name": repo, "private": True, "visibility": "private", "owner": {"login": company}}]

            def open_issues(github, org, name, labels, status):
                self.assertEqual((github, org, name, labels, status), (gh, company, repo, None, "open"))
                return [dict(issue) for issue in self.issues.get(name, []) if issue["state"] == "open"]

            gh.org_repos.side_effect = org_repos
            seal(gh)
            issues.side_effect = open_issues
            self.assertEqual(schedule.plan_doctor(cfg, self.job), 0)
        return schedule.read_json(str(self.output))

    def assert_tickets(self, plan, repo, month, *thresholds):
        self.assertCountEqual(
            [(ticket["repo"], ticket["key"]) for ticket in plan["tickets"]],
            [(repo, f"copilot:{month}:share{threshold}") for threshold in thresholds],
        )

    def test_the_forges_branches_are_kept_for_the_next_run(self):
        about = {"namespace": "forgejo-bromigos", "repo": "bromigos-work/app", "branch": "feat/a", "commit": "1" * 40, "what": "own"}
        lab = {"schema": 1, "results": {"forge_branches": {"status": "ok", "series": [{"labels": about, "value": 1}]}}}
        self.assertEqual(self.plan("bromigos", "agents", "2026-12-03", None, lab=lab)["state"]["forge_branches_seen"],
                         {"bromigos-work/app feat/a": {"commit": "1" * 40, "since": "2026-12-03T12:00:00Z", "whose": ""}})

    def test_shared_thresholds(self):
        for company, repo in COMPANIES:
            for credits, thresholds in ((4999, ()), (5000, (50,)), (7999, (50,)), (8000, (50, 80))):
                with self.subTest(company=company, credits_per_company=credits):
                    plan = self.plan(company, repo, "2026-12-03", credits)
                    self.assert_tickets(plan, repo, "2026-12", *thresholds)

    def test_uneven_shares_cross_together(self):
        # Of 20,000 credits: bromigos alone stays at 5% and northwind alone under
        # 50% or 80%; both companies' keys together still fall short, and only
        # every key's copilot-* calls summed reach the threshold. 15,999 is one
        # credit short of 80%, so only the 50% notice is planned.
        cases = (
            ((1000, 7000, 1999), ()),
            ((1000, 7000, 2000), (50,)),
            ((1000, 13000, 1999), (50,)),
            ((1000, 13000, 2000), (50, 80)),
        )
        for company, repo in COMPANIES:
            for spends, thresholds in cases:
                with self.subTest(company=company, spends=spends):
                    plan = self.plan(company, repo, "2026-12-03", None, lab=uneven_reading(*spends))
                    self.assert_tickets(plan, repo, "2026-12", *thresholds)

    def file(self, plan, company, repo, closed=False):
        # File each planned ticket as an issue in the repository and record
        # it in the shape file_doctor saves. `closed`: the owner has since
        # closed it, so GitHub's open list no longer shows it.
        state = plan["state"]
        filed = self.issues.setdefault(repo, [])
        for ticket in plan["tickets"]:
            self.assertEqual(ticket["repo"], repo)
            number = len(filed) + 1
            filed.append({"number": number, "title": ticket["title"], "state": "closed" if closed else "open", "labels": []})
            state["findings"][ticket["key"]]["ticket"] = f"{company}/{repo}#{number}"
        return state

    def test_staggered_thresholds_file_once(self):
        # The 50% notice is filed on its own first; crossing 80% later in the
        # same month must plan the 80% notice alone, not the 50% one again,
        # and filing the 50% notice must not hold back the 80% one.
        for company, repo in COMPANIES:
            with self.subTest(company=company):
                half = self.plan(company, repo, "2026-12-03", 6000)
                self.assert_tickets(half, repo, "2026-12", 50)
                state = self.file(half, company, repo)

                same = self.plan(company, repo, "2026-12-04", 7999, state)
                self.assert_tickets(same, repo, "2026-12")
                state = same["state"]

                four_fifths = self.plan(company, repo, "2026-12-10", 8000, state)
                self.assert_tickets(four_fifths, repo, "2026-12", 80)
                state = self.file(four_fifths, company, repo)

                for date, credits in (("2026-12-11", None), ("2026-12-12", 9000)):
                    with self.subTest(date=date):
                        plan = self.plan(company, repo, date, credits, state)
                        self.assert_tickets(plan, repo, "2026-12")
                        state = plan["state"]

                rollover = self.plan(company, repo, "2027-01-03", 6000, state)
                self.assert_tickets(rollover, repo, "2027-01", 50)

    def test_open_notice_holds_without_saved_state(self):
        # With the saved state lost, the open 50% notice in the repository
        # still keeps it from being filed twice (tickets.select drops a title
        # an open issue has); the 80% notice, not yet filed, is planned.
        for company, repo in COMPANIES:
            with self.subTest(company=company):
                half = self.plan(company, repo, "2026-12-03", 6000)
                self.assert_tickets(half, repo, "2026-12", 50)
                self.file(half, company, repo)

                plan = self.plan(company, repo, "2026-12-10", 8000)
                self.assert_tickets(plan, repo, "2026-12", 80)

    def test_monthly_deduplication(self):
        for company, repo in COMPANIES:
            with self.subTest(company=company):
                initial = self.plan(company, repo, "2026-12-03", 8000)
                self.assert_tickets(initial, repo, "2026-12", 50, 80)
                # Both notices are filed and then closed by the owner, so no
                # open issue's title holds them back: only the saved state
                # does ("not again, even if that ticket was closed",
                # scripts/schedule.py plan_doctor).
                state = self.file(initial, company, repo, closed=True)

                for date, credits in (("2026-12-04", None), ("2026-12-05", 5000), ("2026-12-06", 8500)):
                    with self.subTest(date=date):
                        plan = self.plan(company, repo, date, credits, state)
                        self.assert_tickets(plan, repo, "2026-12")
                        state = plan["state"]

                rollover = self.plan(company, repo, "2027-01-03", 8000, state)
                self.assert_tickets(rollover, repo, "2027-01", 50, 80)
