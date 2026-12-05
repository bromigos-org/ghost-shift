"""CI heals itself: a pull request GitHub ran no checks for gets
them started again; a crashed job is re-run once; while GitHub itself is down
the tick starts nothing and marks nothing stale or stuck, and starts again
after."""

from __future__ import annotations

import json
import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import BOT, NOW, SHA, FakeGitHub

from agentlib import doctor, ghstatus, planner

import test_planner as tp

DOWN = {"components": [{"name": "Actions", "status": "major_outage"}, {"name": "Webhooks", "status": "partial_outage"},
                       {"name": "Copilot", "status": "major_outage"}]}


class TheStatusPage(unittest.TestCase):
    def test_an_outage_of_what_runs_need(self):
        self.assertEqual(ghstatus.outage_of(DOWN), "GitHub reports a major outage of Actions, Webhooks (githubstatus.com)")

    def test_degraded_or_elsewhere_is_no_outage(self):
        self.assertEqual(ghstatus.outage_of({"components": [{"name": "Actions", "status": "degraded_performance"},
                                                            {"name": "Copilot", "status": "major_outage"}]}), "")
        self.assertEqual(ghstatus.outage_of({"components": [{"name": "Actions", "status": "operational"}]}), "")
        self.assertEqual(ghstatus.outage_of("nonsense"), "")

    def test_an_unreadable_page_pauses_nothing(self):
        def fails(url):
            raise OSError("no route")
        self.assertEqual(ghstatus.read(fails), "")
        self.assertEqual(ghstatus.read(lambda url: b"<html>"), "")
        self.assertTrue(ghstatus.read(lambda url: json.dumps(DOWN).encode()).startswith("GitHub reports a major outage"))


OUTAGE = "GitHub reports a major outage of Actions (githubstatus.com)"


def plan(gh, outage="", **more):
    return planner.build_plan(fx.cfg(), gh, NOW, 2, (), outage=outage, **more)


class ThePlannerWaitsOutAnOutage(unittest.TestCase):
    def test_nothing_starts_and_it_says_why(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        p = plan(gh, OUTAGE)
        self.assertEqual(tp.actions(p, "work"), [])
        self.assertEqual(p["outage"], OUTAGE)
        self.assertTrue(any(w["number"] == 7 and f"not started while {OUTAGE}" in w["why"] for w in p["waiting"]), p["waiting"])

    def test_it_starts_again_on_the_first_tick_after(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        self.assertEqual(len(tp.actions(plan(gh, ""), "work")), 1)
        self.assertNotIn("outage", plan(gh, ""))

    def test_a_stale_working_label_is_not_cleared_nor_stuck(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_pull("app", 12, 7, labels=("agent", "agent-working"))
        gh.events[("app", 12)] = [fx.labeled("agent-working", BOT, fx.ago(minutes=106))]
        gh.run_ledger(fx.started("app", 7, epoch="0", kind="stale"))
        p = plan(gh, OUTAGE)
        self.assertEqual(p["actions"], [], "not cleared, and not stuck though it went stale before")
        self.assertTrue(any("not counted as stale while it lasts" in w["why"] for w in p["waiting"]))

    def test_no_review_starts_and_no_dead_review_counts(self):
        def green():
            gh = FakeGitHub()
            gh.add_repo("app")
            gh.add_pull("app", 12, 7)
            gh.checks[("app", SHA)] = [tp.suite_check("tests", 1)]
            return gh
        self.assertEqual(len(tp.actions(plan(green()), "review")), 1, "without an outage, the green pull request is reviewed")
        p = plan(green(), OUTAGE)
        self.assertEqual(tp.actions(p, "review"), [])
        self.assertEqual(tp.actions(p, "stuck"), [])
        self.assertTrue(any("no review started while" in w["why"] for w in p["waiting"]))

    def test_no_schedule_starts(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        due = [type("S", (), {"id": "nightly", "when": "daily 00:00", "name": "Nightly"})()]
        made = planner._Planner(fx.cfg(), gh, NOW, 2, due)
        made.outage = OUTAGE
        made.handle_schedules()
        self.assertEqual([a for a in made.actions if a["type"] == "schedule"], [])
        self.assertEqual(made.schedule_report[0]["why"], f"not started while {OUTAGE}")


def pull(**over):
    return {"repo": "app", "number": 12, "title": "A change", "url": "https://github.com/acme/app/pull/12", "head_sha": "a" * 40, "minutes": 25.0,
            "same_repo": True, "auto_merge": False, "draft": False, **over}


class TheDoctorStartsMissingChecks(unittest.TestCase):
    def test_a_pull_request_with_no_checks_is_started_again_once(self):
        (found,) = doctor.check_no_checks({"no_checks": [pull()]})
        self.assertEqual((found.action, found.severity), ("rerun", "slow"))
        self.assertEqual({k: found.rerun[k] for k in ("repo", "pull", "sha", "retrigger")}, {"repo": "app", "pull": 12, "sha": "a" * 40, "retrigger": True})
        self.assertIn("GitHub missed the push", found.rerun["comment"]["body"])

    def test_too_soon_or_too_old_is_left(self):
        self.assertEqual(doctor.check_no_checks({"no_checks": [pull(minutes=9), pull(minutes=60 * 49)]}), [])

    def test_never_twice_for_one_commit(self):
        (found,) = doctor.check_no_checks({"no_checks": [pull()], "retriggered": [{"repo": "app", "sha": "a" * 40, "at": "x"}]})
        self.assertEqual((found.action, found.severity), ("none", "block"))
        self.assertIn("a person's question", found.evidence[-1])

    def test_forks_auto_merge_and_the_cap(self):
        fork, auto = doctor.check_no_checks({"no_checks": [pull(same_repo=False), pull(number=13, auto_merge=True)]})
        self.assertEqual((fork.action, auto.action), ("none", "none"))
        many = doctor.check_no_checks({"no_checks": [pull(number=n, head_sha=f"{n:040x}") for n in range(1, 6)]})
        self.assertEqual([f.action for f in many].count("rerun"), doctor.MAX_RETRIGGERS)

    def test_nothing_is_started_while_github_is_down(self):
        (found,) = doctor.check_no_checks({"no_checks": [pull()], "outage": OUTAGE})
        self.assertEqual((found.action, found.key), ("none", "no_checks:outage"))

    def test_the_state_remembers_what_it_started(self):
        now = NOW
        state = {"retriggered": [{"at": doctor.iso(now - timedelta(hours=1)), "repo": "app", "sha": "a" * 40},
                                 {"at": doctor.iso(now - timedelta(hours=72)), "repo": "app", "sha": "b" * 40}]}
        self.assertEqual([e["sha"] for e in doctor.recent_retriggered(state, now)], ["a" * 40])
        kept, _changes = doctor.update_state(state, [], now)
        self.assertEqual([e["sha"] for e in kept["retriggered"]], ["a" * 40])

    def test_it_is_a_check_of_the_doctor(self):
        from agentlib import schedules
        self.assertIn("no_checks", [name for name, _ in doctor.CHECKS])
        self.assertIn("no_checks", schedules.DOCTOR_CHECKS)


class TheRetrigger(unittest.TestCase):
    def test_closed_and_reopened(self):
        import schedule as schedule_script
        calls = []
        gh = type("G", (), {"request": lambda self, method, path, body=None: calls.append((method, path, body))})()
        said = schedule_script.retrigger(gh, "acme", {"repo": "app", "pull": 12, "sha": "a" * 40})
        self.assertEqual(calls, [("PATCH", "repos/acme/app/pulls/12", {"state": "closed"}), ("PATCH", "repos/acme/app/pulls/12", {"state": "open"})])
        self.assertIn("Closed and reopened", said)


class ACrashIsRerunOnce(unittest.TestCase):
    def test_exit_139_is_a_known_flake(self):
        log = "test_x ... ok\n2026-12-02T20:30:07.7652333Z ##[error]Process completed with exit code 139.\n"
        self.assertEqual(doctor.flake_signature(log)[0], "segfault")
        self.assertIsNone(doctor.flake_signature("##[error]Process completed with exit code 1."))


if __name__ == "__main__":
    unittest.main()
