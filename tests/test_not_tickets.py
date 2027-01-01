"""What asks for nothing is not a ticket (agentlib/nottickets.py; docs/tickets.md,
"Things that are not tickets"), and the copy of a ticket is not a new one
(agentlib/pile.py `back`). Each kind is shown with the tickets beside it that
must still be filed. Invented names; the titles' shapes are real ones."""

import dataclasses
import os
import sys
import types
import unittest
from datetime import timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_github as fx  # noqa: E402
import schedule  # noqa: E402
import test_pile  # noqa: E402
import test_roadmap_planner as roadmap  # noqa: E402
import test_system_work as calls  # noqa: E402
from agentlib import config, doctor, pile, planner, schedules, systemwork, trackeritems, wrapup  # noqa: E402
from agentlib.filing import Filing  # noqa: E402

KEEP, FILE = Filing(), Filing(notes="file")
# Lines of a call's notes the system filed, and asks it must not lose.
STATES = ("No decisions recorded", "No decisions in the desk notes", "Two earlier call records read", "Could not reach: Meet call",
          "Agenda and founder decisions still pending", "Three call pages loaded but not presented", "Picture of the final page kept",
          "Demo, agenda, and pre-call brief still uncovered")
ASKS = ("Make the brief use this week's numbers", "Remove the unused game", "Record notes and transcripts for every meeting",
        "No decision record is written when a call ends early", "Keep the pending list on the page", "Read call records from the store",
        "The first visual mood board still missed the mark")


class Switch(unittest.TestCase):
    def test_it_is_on_unless_the_business_says_file(self):
        self.assertTrue(config.parse(fx.BUSINESS).filing.keeps_notes)
        self.assertFalse(config.parse(fx.BUSINESS + "filing:\n  notes: file\n").filing.keeps_notes)
        for bad in ("filing:\n  notes: maybe\n", "filing:\n  note: keep\n", "filing: keep\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + bad)


class CallNotes(unittest.TestCase):
    """At the home, a peer's report; in a company's own wrap-up, its items."""

    def home(self, title, filing):
        report = {"business": "other", **calls.Planner.REPORT, "title": title}
        stub = types.SimpleNamespace(
            cfg=types.SimpleNamespace(trackers=("plane",), plane=types.SimpleNamespace(create_project="BROMI"), filing=filing,
                                      system_work=config.SystemWork(home=True, project="BROMI")),
            system_in=[report], tracker_lines=[], tracker_notes=[], ticket_updates={"plane": [], "linear": []}, control="agents",
            docs={"plane": {"projects": [{"identifier": "BROMI", "backlog": [], "items": []}]}}, actions=[])
        stub.hold_to_catalog = lambda kind, project, key, labels, fields: (labels, fields)
        stub.act = lambda type_, why, **fields: stub.actions.append(dict(fields, type=type_, why=why))
        planner._Planner.file_system_reports(stub, "BROMI")
        return stub

    def test_a_report_that_only_says_how_things_stand_is_not_filed(self):
        for title in STATES:
            stub = self.home(title, KEEP)
            self.assertEqual(stub.actions, [], title)
            self.assertIn("only says how things stand", stub.tracker_notes[0])

    def test_an_ask_or_a_complaint_is(self):
        for title in ASKS:
            self.assertEqual(len(self.home(title, KEEP).actions), 1, title)

    def test_the_old_way_files_it(self):
        self.assertEqual(len(self.home(STATES[0], FILE).actions), 1)

    def built(self):
        built = calls.built()
        nobody = calls.item("highlight", "VECTOR's notes have no decisions", 4, title="No decisions recorded", about="system", lines=[4])
        built["items"].append(nobody)
        return built, nobody

    def test_a_line_of_the_notes_nobody_said_stays_in_the_wrap_up(self):
        built, nobody = self.built()
        chosen = systemwork.sort(built, home=True, record_text=calls.RECORD_TEXT, keep_notes=True)
        self.assertNotIn(nobody, chosen)
        self.assertEqual([i["line"] for i in chosen], [4, 6], "what a person said in the call is still filed, complaint or ask")
        self.assertIn("No decisions recorded", wrapup.render(calls.RECORD, built, []), "and the line is still on the page")
        built, nobody = self.built()
        self.assertIn(nobody, systemwork.sort(built, home=True, record_text=calls.RECORD_TEXT))


class JobsLooks(unittest.TestCase):
    """A job's "check this once"."""

    JOB = schedules.parse("roadmap-planner", roadmap.JOB)

    def shaped(self, filing, **changes):
        raw = [roadmap.proposal(**{"kind": "ops", "size": 1, "paths": [], "labels": [], "module": "", "cycle": "", "estimate": "", **changes})]
        cfg = dataclasses.replace(roadmap.lenient(), filing=filing)
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": "", "TRACKER_SNAPSHOT_FILE": ""}):
            return schedule.shaped_tracker_items(raw, self.JOB, cfg)[:2]

    def test_it_stays_in_the_digest(self):
        for title in ("Confirm whether the two shell jobs cleared", "Verify the pending dependency update before merge",
                      "Pinpoint where the scheduled tick stopped", "Name the first failing test behind the red line"):
            items, notes = self.shaped(KEEP, title=title)
            self.assertEqual(items, [], title)
            self.assertTrue(any(n.startswith("kept here, not filed") and title in n for n in notes), notes)

    def test_a_change_is_filed_however_small(self):
        for changes in ({"title": "Plan automatic checks for the video project"}, {"title": "Check the parser's last line", "kind": "fix"},
                        {"title": "Verify the manual names the new port", "paths": ["docs/manual.md"]},
                        {"title": "Find every place that reads the old key", "size": 40}):
            self.assertEqual(len(self.shaped(KEEP, **changes)[0]), 1, changes)

    def test_the_old_way_files_it(self):
        self.assertEqual(len(self.shaped(FILE, title="Confirm whether the two shell jobs cleared")[0]), 1)


class ReviewersRemarks(unittest.TestCase):
    def test_a_count_of_remarks_is_no_ticket_and_a_step_that_stops_tickets_is(self):
        from agentlib import nottickets
        def finding(key):
            return doctor.Finding(key, "friction", "slow", "Friction", "x", [], "ticket", "control", {})
        self.assertTrue(nottickets.doctor_count(finding("friction:finding:Swallowed error")))
        self.assertFalse(nottickets.doctor_count(finding("friction:stop:starts")))
        self.assertFalse(nottickets.doctor_count(finding("friction:correction:reverts")))
        self.assertFalse(nottickets.doctor_count(doctor.Finding("friction:finding:x", "pipeline", "slow", "t", "x", [], "ticket", "control", {})))


class CopiesOfATicket(unittest.TestCase):
    """The control repository's copy of a tracker item, idle for a day."""

    def tick(self, filing, pulls=()):
        p = planner._Planner.__new__(planner._Planner)
        p.unlisted, p.now, p.actions, p.tracker_notes = set(), test_pile.NOW, [], []
        p.cfg = mock.Mock(bot_login="acme-bot[bot]", org="acme", control_repo="control", filing=filing)
        p.gh = mock.Mock()
        p.gh.pulls_for_branch = lambda *a, **k: list(pulls)
        p.open_issues = {"control": {i["number"]: i for i in (
            test_pile.issue(30, "Show the model each job uses (ACME-7)", "agent-filed", "plane", hours=30),
            test_pile.issue(31, "The intake job stopped", "for:lead", hours=30),
            test_pile.issue(32, "Read the calendar once (ACME-8)", "agent-filed", "plane", hours=3))}}
        p.act = lambda type_, why, **fields: p.actions.append({"type": type_, "why": why, **fields})
        p.docs, p.tracker_lines, p.schedule_list = {}, [], []
        p.ticket_lines = {"plane": [{"repo": "control", "issue": 30, "ref": "ACME-7"}, {"repo": "control", "issue": 32, "ref": "ACME-8"},
                                    {"repo": "app", "issue": 31, "ref": "ACME-9"}]}
        p.lead_line_ok = lambda line: True
        p.pile_context = lambda issues: {"tracker": True, "pages": {}, "doctors": set(), "held": set()}
        with mock.patch.object(trackeritems, "target", lambda cfg: ("plane", "ACME")):
            p.handle_pile()
        return p.actions

    def test_it_goes_back_to_its_ticket_and_nothing_new_is_filed(self):
        actions = self.tick(KEEP)
        (back,) = [a for a in actions if a.get("number") == 30]
        self.assertEqual((back["type"], back["move"]), ("pile_close", "back"))
        self.assertIn("The ticket is ACME-7", back["comment"])
        self.assertEqual([a["item"]["key"] for a in actions if a["type"] == "file_tracker_item"], ["pile/control/31"],
                         "an issue that is no copy is filed as before, another repository's copy with its number or not")
        self.assertFalse([a for a in actions if a.get("number") == 32], "not a day old: left alone")

    def test_not_while_a_pull_request_for_it_is_open(self):
        self.assertFalse([a for a in self.tick(KEEP, pulls=[{"number": 40}]) if a.get("number") == 30])

    def test_the_old_way_files_a_second_ticket(self):
        self.assertEqual([a["item"]["key"] for a in self.tick(FILE) if a["type"] == "file_tracker_item"], ["pile/control/30", "pile/control/31"])


if __name__ == "__main__":
    unittest.main()
