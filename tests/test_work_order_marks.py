"""What a ticket was marked goes with it (agentlib/workorder.py): into its
GitHub copy, onto the ticket filed in its place and its parts; and the system
may suggest a priority, never set one."""

import unittest
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import BOT

from agentlib import doctor, planner, schedroute, splitparts, ticketshape, ticketstyle, trackeritems, trackers, workorder as wo

import test_plane as tp
import test_work_order_tick as tw

TICKET = {"title": "Fix the parser", "why": "It drops a file's last line.", "acceptance": "The test passes.", "kind": "fix", "repo": "app", "size": 10,
          "evidence": ["app#1"]}


class Marks(unittest.TestCase):
    def test_the_copys_line_reads_back(self):
        for facts in ({"priority": "high", "due": "2026-12-20", "cycle": "current", "first": True}, {"suggested": "medium", "cycle": "next"}, {"priority": "low"}):
            said = wo.line(wo.Facts(ref="A-1", **facts))
            self.assertEqual(wo.read_line(f"Filed for a ghost from Plane.\n{said}\nmore"), facts, said)
        self.assertEqual(wo.line(wo.Facts(ref="A-1")), "", "nothing to say")
        self.assertEqual(wo.read_line("Order when filed: marked whatever, due soon."), {})

    def test_a_mark_changed_since_makes_the_copy_no_other_ticket(self):
        one = tp.parsed(tp.item(7))
        body = trackers.PLANE.ticket_body({**one, "order": "Order when filed: marked high."}, "")[0]
        self.assertIn("\nOrder when filed: marked high.", body)
        self.assertTrue(trackers.PLANE.same_ticket({"body": body}, one, ""))
        self.assertTrue(trackers.PLANE.same_ticket({"body": body}, {**one, "order": "Order when filed: marked low."}, ""))
        self.assertFalse(trackers.PLANE.same_ticket({"body": body.replace("empty", "full")}, one, ""))

    def test_a_persons_priority_wins_over_a_suggestion(self):
        order = wo.Order("2026-12-17")
        rows = [wo.Facts(ref="A-1", suggested="high"), wo.Facts(ref="A-2", priority="low", suggested="urgent"), wo.Facts(ref="A-3", priority="medium")]
        self.assertEqual([f.ref for f in sorted(rows, key=order.key)], ["A-1", "A-3", "A-2"])
        self.assertEqual(order.why(rows[0]), "Next because the system suggests it is high, and it has waited longest of those.")

    def test_a_part_keeps_its_items_marks(self):
        row = {"id": tp.uid(7), "ref": "ACME-7", "project": "ACME", "name": "Fix it", "priority": "high", "due": "2026-12-20", "cycle": "current",
               "labels": ["this-first"]}
        (made,) = splitparts.size_items(row, [{"title": "Fix the parser's first half", "what": "x", "acceptance": "Done when the test passes."}], "app", 5)
        self.assertEqual(made["fields"], {"parent": "ACME-7", "priority": "high", "due": "2026-12-20", "cycle": "current"})
        self.assertEqual(made["labels"], ["repo:app", "this-first"])


class Suggestions(unittest.TestCase):
    def test_a_ghosts_own_words_make_medium_at_most_and_only_with_a_reason(self):
        made, why, notes = ticketshape.check({**TICKET, "priority": "urgent", "priority_why": "The nightly import stops on it."})
        self.assertEqual((why, made["priority"]), ("", "medium"))
        self.assertTrue(any("urgent counts as medium" in note for note in notes))
        self.assertIn({"label": "Suggested priority", "text": "medium, because The nightly import stops on it."}, ticketstyle.document(made, "", "k/1")["details"])
        made, _why, notes = ticketshape.check({**TICKET, "priority": "low"})
        self.assertNotIn("priority", made)
        self.assertTrue(any("`priority` was left out" in note for note in notes), "no reason, no suggestion")
        made, _why, _notes = ticketshape.check({**TICKET, "labels": ["suggested:urgent", "ui"]})
        self.assertEqual(made["labels"], ["ui"], "nor by a label it picks")

    def test_it_never_goes_into_the_trackers_own_field(self):
        made, _why, _notes = ticketshape.check({**TICKET, "priority": "medium", "priority_why": "The nightly import stops on it."})
        self.assertEqual(trackeritems.fields_of(made), {})

    def test_severities_read_by_code(self):
        self.assertEqual([wo.alert_priority(f"The lab alert X fired (severity {s}) in y.") for s in ("critical", "warning", "info", "odd")], ["urgent", "medium", "low", ""])
        entry = schedroute.entry("Shift doctor: the lane is stuck", "It waits.", "app", "Shift doctor", "agents", fx.NOW, suggested=wo.FROM_DOCTOR["block"])
        self.assertIn("suggested:high", entry["labels"])
        self.assertIsNotNone(trackeritems.item(entry["identity"], "ACME", entry["title"], entry["text"], entry["labels"]))
        self.assertIsNone(trackeritems.item(entry["identity"], "ACME", "T", "x", ["suggested:now"]), "the system's shape or nothing")


class Read(tw.Tick):
    """What the start line reads of an issue with the tracker unread."""

    def issue(self, number, body, user=BOT):
        self.gh.items.setdefault("app", []).append(dict(fx.issue(number, ("agent-filed", "agent-ready"), user=user), body=body, created_at=fx.ago(hours=number)))
        self.gh.events[("app", number)] = [fx.labeled("agent-ready", at=fx.ago(hours=number))]

    def doctor(self, *tickets):
        """The shift doctor's own issue, whose state still lists these tickets' findings."""
        self.gh.control_issues = [i for i in self.gh.control_issues if i["title"] != "Shift doctor"]
        state = doctor.pack_state({"schema": 1, "findings": {f"k{n}": {"ticket": ticket} for n, ticket in enumerate(tickets)}})
        self.gh.state_issue("Shift doctor", 44, month="")
        self.gh.control_issues[-1]["body"] = f"{doctor.STATE_START}\n{state}\n{doctor.STATE_END}"

    def first(self, plane=None, events=None):
        job = SimpleNamespace(id="shift-doctor", name="Shift doctor", kind="doctor", lab_repo="")
        with mock.patch.object(planner._Planner, "handle_schedules", lambda self: None), mock.patch.object(planner._Planner, "handle_tracker_items", lambda self: None):
            p = planner.build_plan(self.cfg, self.gh, fx.NOW, 2, (job,), plane=plane, event_tickets=events)
        return [(a["issue"], a["why_next"]) for a in p["actions"] if a["type"] == "work"]

    def test_the_copys_footer_the_doctors_level_and_a_ghosts_words(self):
        copy = trackers.PLANE.ticket_body({**tp.parsed(tp.item(7)), "order": "Order when filed: marked high."}, "")[0]
        self.issue(5, "A plain ticket.")
        self.issue(1, copy)
        self.assertEqual(self.first()[0], (1, "Next because it is marked high, and it has waited longest of those. 1 other ready ticket comes after it."))
        self.gh.items["app"] = []
        self.issue(6, "### What\n\nFix.\n\nOrder when filed: this first.\nSuggested priority: high\n- **Suggested priority:** urgent, because I say so\n\n---\nFor the system: key ghost/1/task/1")
        self.issue(2, 'It is stuck.\n\n---\nFiled by the scheduled job "Shift doctor" (docs).\nSuggested priority: high (the check\'s own level).')
        self.doctor(f"{fx.ORG}/app#2")
        got = self.first()
        self.assertIn("the system suggests it is high", got[0][1])
        self.assertEqual(got[0][0], 2, "a ghost's words under no rule of the system's count as medium at most")
        self.doctor()
        self.assertEqual(self.first()[0][0], 6, "the doctor finds it no more: its level is gone")

    def test_a_severitys_suggestion_ends_with_the_alarm_or_the_finding(self):
        key, finding = "ghost/77/event/1", "finding/0123456789abcdef/20261201"
        alert = "<p>The lab alert DiskSlow fired (severity warning) in db. Alertmanager sent it.</p>"
        rows = {"alert": dict(key=key, description_html=alert, labels=["suggested:medium"]), "doctor": dict(key=finding, labels=["suggested:high"]),
                "job": dict(key="schedule/retro/1001/1", labels=["suggested:low"]), "made up": dict(key="schedule/retro/1001/2", labels=["suggested:urgent"])}

        def suggests(events, *found):
            self.doctor(*found)
            made = planner._Planner(self.cfg, self.gh, fx.NOW, 2, (SimpleNamespace(id="shift-doctor", name="Shift doctor", kind="doctor", lab_repo=""),))
            made.event_in = events
            made.load_runs()
            made.load_ledgers()
            return {name: made.suggestion(dict(row, created_at=fx.ago(days=3)), row.get("description_html") or "") for name, row in rows.items()}
        self.assertEqual(suggests({"open": [key]}, f"tracker:{finding}"), {"alert": "medium", "doctor": "high", "job": "low", "made up": ""})
        self.assertEqual(suggests({"open": []}), {"alert": "", "doctor": "", "job": "low", "made up": ""}, "both cleared; the labels are still on")


if __name__ == "__main__":
    unittest.main()
