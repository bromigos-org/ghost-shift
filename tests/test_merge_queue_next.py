"""The shift doctor's `merge_queue_next` check (agentlib/doctor.py): once every
repository the lab merge queue drives has had a whole week with no lost merge
and merges landing, the next repository of agents, bromigOS, brodec that it
still watches is one decision-ready ticket on the coordinator's lane, with the
lab-infra values change and the coordinator's `merge-queue.lab-driven` line. The
numbers reach it from the lab's `merge_queue_week` query."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path

import os
import tempfile

from agentlib import config, doctor, schedules

SCHEDULES = os.path.join(config.repo_root(), "schedules")
DOCTOR_SCHEDULE = """---
name: Doctor
purpose: "Checks the system"
category: doctor
when: hourly :20
kind: doctor
tools: [github-read, lab-read]
merge_queue_order: [one, two]
may_file: 1
repos: any
---
Write this hour's digest from the findings, in a few lines.
"""


def week(**repos):
    """The lab's answer: {repo: {what: value}}, as `merge_queue_week` series."""
    series = [{"labels": {"repo": repo, "what": what}, "value": value} for repo, whats in repos.items() for what, value in whats.items()]
    return {"schema": 1, "taken_at": "2026-12-22T09:30:00Z", "results": {"merge_queue_week": {"status": "ok", "series": series}}}


CLEAN = {"shadow_now": 0, "shadow_max_7d": 0, "samples_6d_ago": 60, "lost_7d": 0, "merged_7d": 41}
WATCHING = {"shadow_now": 1, "shadow_max_7d": 1, "samples_6d_ago": 60, "lost_7d": 0, "merged_7d": 0}


ORDER = ["agents", "bromigOS", "brodec"]


def check(lab, order=ORDER):
    return doctor.check_merge_queue_next({"control_repo": "control", "org": "acme", "merge_queue_order": order}, lab)


class Check(unittest.TestCase):
    def test_a_clean_week_on_homelab_files_agents_once(self):
        (ticket,) = check(week(lab-infra=CLEAN, agents=WATCHING, bromigOS=WATCHING, brodec=WATCHING))
        self.assertEqual((ticket.key, ticket.check, ticket.action, ticket.repo, ticket.lane, ticket.facts, ticket.ticket_title),
                         ("merge_queue_next:agents", "merge_queue_next", "ticket", "control", "coordinator", {"next": "agents"},
                          "Lab merge queue: drive agents"))
        for heading in ("## What this is", "## Why it matters", "## If you accept", "## If you decline", "## Size and risk", "## Who raised it",
                        "## Details for whoever does the work", "## Done when"):
            self.assertIn(heading, ticket.ticket_body)
        self.assertIn("`helm/merge-queue/values.yaml`", ticket.ticket_body, "the exact lab-infra change")
        self.assertIn("drops `shadow: true`", ticket.ticket_body)
        self.assertIn("add `agents` to the coordinator's `merge-queue.lab-driven` list", ticket.ticket_body, "the coordinator's line")
        self.assertIn("`acme/agents#N merged`", ticket.ticket_body)
        self.assertIn("lab-infra: driven by the lab queue the whole week, 41 merged, 0 lost", ticket.summary)

    def test_the_order_is_agents_then_bromigos_then_brodec(self):
        (ticket,) = check(week(lab-infra=CLEAN, agents=CLEAN, bromigOS=WATCHING, brodec=WATCHING))
        self.assertEqual(ticket.facts, {"next": "bromigOS"})
        (ticket,) = check(week(lab-infra=CLEAN, agents=CLEAN, bromigOS=CLEAN, brodec=WATCHING))
        self.assertEqual(ticket.facts, {"next": "brodec"})
        self.assertEqual(check(week(lab-infra=CLEAN, agents=CLEAN, bromigOS=CLEAN, brodec=CLEAN)), [], "every repository drives: nothing")

    def test_a_short_or_unclean_week_holds_it(self):
        cases = {
            "driven for less than the week": dict(CLEAN, shadow_max_7d=1),
            "no series six days ago": dict(CLEAN, samples_6d_ago=0),
            "a lost merge": dict(CLEAN, lost_7d=1),
            "nothing merged": dict(CLEAN, merged_7d=0),
        }
        for why, lab-infra in cases.items():
            self.assertEqual(check(week(lab-infra=lab-infra, agents=WATCHING, bromigOS=WATCHING, brodec=WATCHING)), [], why)

    def test_every_driven_repository_needs_its_week(self):
        young = dict(CLEAN, shadow_max_7d=1)
        self.assertEqual(check(week(lab-infra=CLEAN, agents=young, bromigOS=WATCHING, brodec=WATCHING)), [],
                         "agents drove less than a week: bromigOS waits")

    def test_nothing_without_the_lab_or_a_driven_repository(self):
        self.assertEqual(check(None), [])
        self.assertEqual(check({"schema": 1, "results": {"merge_queue_week": {"status": "error", "reason": "URLError"}}}), [])
        self.assertEqual(check(week(lab-infra=WATCHING, agents=WATCHING)), [], "nothing drives yet")

    def test_the_order_comes_from_the_doctors_schedule(self):
        self.assertEqual(check(week(lab-infra=CLEAN, agents=WATCHING, brodec=WATCHING), order=["brodec", "agents"])[0].facts, {"next": "brodec"})
        self.assertEqual(check(week(lab-infra=CLEAN, agents=WATCHING), order=[]), [], "no order: nothing")
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "doctor.md"), "w", encoding="utf-8") as handle:
                handle.write(DOCTOR_SCHEDULE)
            self.assertEqual(schedules.load_one(folder, "doctor").merge_queue_order, ("one", "two"))
            with open(os.path.join(folder, "bad.md"), "w", encoding="utf-8") as handle:
                handle.write(DOCTOR_SCHEDULE.replace("[one, two]", "[one, one]"))
            with self.assertRaises(schedules.ScheduleError):
                schedules.load_one(folder, "bad")

    @unittest.skipUnless(os.path.isfile(os.path.join(SCHEDULES, "shift-doctor.md")), "a copy for another business has no shift doctor schedule")
    def test_this_businesss_doctor_names_the_order(self):
        self.assertEqual(schedules.load_one(SCHEDULES, "shift-doctor").merge_queue_order, ("agents", "bromigOS", "brodec"))

    def test_it_is_registered(self):
        self.assertIn("merge_queue_next", [name for name, _ in doctor.CHECKS])
        self.assertIn("merge_queue_next", schedules.DOCTOR_CHECKS)
        self.assertIn("merge_queue_next", doctor.CONTROL_REPO_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["merge_queue_week"], ("repo", "what"))


if __name__ == "__main__":
    unittest.main()
