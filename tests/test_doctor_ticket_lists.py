"""The shift doctor's `ticket_lists` check: a company's ticket list in the
session store that is over 30 minutes old is a blocking ticket. On
2026-12-16 the store refused every pass for six hours and nothing said so."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, schedules  # noqa: E402

GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-17T03:20:00Z"}


def lab(*lists, since="2026-12-16T20:00:00Z", expected=True):
    return {"schema": 1, "ticket_lists": {"schema": 1, "now": "2026-12-17T03:20:00Z", "since": since, "expected": expected, "lists": [
        dict(zip(("tracker", "project", "synced_at", "refused_at", "reason"), one)) for one in lists]}}


class TicketLists(unittest.TestCase):
    def test_the_night_of_the_16th(self):
        (found,) = doctor.check_ticket_lists(GITHUB, lab(("plane", "BROMI", "2026-12-16T21:23:41Z", "2026-12-17T03:08:00Z", "same_key_other_content"),
                                                         ("linear", "NOL", "2026-12-17T03:12:00Z", None, None)))
        self.assertEqual((found.severity, found.action, found.lane, found.repo), ("block", "ticket", "lead", "example/agents"))
        self.assertEqual(found.evidence, ["BROMI (plane): last whole list 356 minutes ago (2026-12-16T21:23:41Z); the store refuses each new one: `same_key_other_content`"])
        self.assertTrue(found.ticket_title.startswith("Urgent:"))
        self.assertIn("## Done when", found.ticket_body)

    def test_thirty_minutes_is_the_line(self):
        self.assertEqual(doctor.check_ticket_lists(GITHUB, lab(("plane", "BROMI", "2026-12-17T02:50:00Z", None, None))), [])
        self.assertEqual(len(doctor.check_ticket_lists(GITHUB, lab(("plane", "BROMI", "2026-12-17T02:48:00Z", None, None)))), 1)

    def test_no_pass_at_all_is_old_too_but_not_right_after_a_restart(self):
        (found,) = doctor.check_ticket_lists(GITHUB, lab(since="2026-12-17T02:00:00Z"))
        self.assertIn("no whole list in the 80 minutes since the broker started; no pass has reached the store since", found.evidence[0])
        self.assertEqual(doctor.check_ticket_lists(GITHUB, lab(since="2026-12-17T03:05:00Z")), [])
        self.assertEqual(doctor.check_ticket_lists(GITHUB, lab(expected=False)), [], "a company with no tracker")

    def test_a_lab_that_says_nothing_is_quiet(self):
        for said in (None, {}, {"ticket_lists": {"schema": 2}}, {"ticket_lists": {"schema": 1, "now": "x", "since": "y"}}):
            self.assertEqual(doctor.check_ticket_lists(GITHUB, said), [])

    def test_a_fresh_list_that_is_never_whole(self):
        def said(since, count=0, entries=()):
            block = lab(("plane", "BROMI", "2026-12-17T03:10:00Z", None, None))
            block["ticket_lists"]["lists"][0].update(not_whole_since=since, entries_refused=count, refused_entries=list(entries))
            return doctor.check_ticket_lists(GITHUB, block)
        self.assertEqual(said("2026-12-17T00:20:00Z"), [], "three hours is the line")
        (found,) = said("2026-12-17T00:18:00Z", 3, [{"ref": "ticket 7", "what": "item", "reason": "payload_key_not_allowed:due"},
                                                    {"ref": None, "what": "module", "reason": "name_too_long"}])
        self.assertEqual(found.evidence, ["BROMI (plane): no whole list for 182 minutes; the store refuses ticket 7: `payload_key_not_allowed:due`, "
                                          "a module: `name_too_long` and 1 more"])
        self.assertEqual((found.key, found.severity, found.action, found.lane), ("ticket_lists:never_whole", "slow", "ticket", "lead"))
        self.assertIn("the tracker's own list was cut", said("2026-12-16T20:00:00Z")[0].evidence[0])
        self.assertEqual(said("yesterday"), [])
        old = lab(("plane", "BROMI", "2026-12-17T00:00:00Z", None, None))
        old["ticket_lists"]["lists"][0].update(not_whole_since="2026-12-17T00:00:00Z", entries_refused=0, refused_entries=[])
        self.assertNotIn("ticket_lists:never_whole", [f.key for f in doctor.check_ticket_lists(GITHUB, old)], "no longer fresh: the other ticket says it")

    def test_it_is_registered(self):
        self.assertIn("ticket_lists", [name for name, _ in doctor.CHECKS])
        for names in (schedules.DOCTOR_CHECKS, doctor.LAB_CHECKS, doctor.CONTROL_REPO_CHECKS):
            self.assertIn("ticket_lists", names)


if __name__ == "__main__":
    unittest.main()
