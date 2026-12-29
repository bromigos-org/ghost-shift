"""The roadmap planner's parts (docs/schedules.md, "The roadmap planner"):
`goals-read`, a job's system `labels`, its proposals deduplicated against the
tracker's open items and carrying the ticket's labels and fields, and the
tick holding those to the tracker's catalog.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import schedule  # noqa: E402
from agentlib import config, planner, schedules, trackeritems, trackerread  # noqa: E402

JOB = """---
name: Roadmap planner
when: mon 08:30
tools: [github-read, tracker-read, goals-read]
may_file: 6
file_to: tracker
shape: ticket
labels: [roadmap]
---
The weekly roadmap pass, ticket by ticket.
"""


def lenient():
    """This business's config with the ticket standard not enforced: these
    tests are about duplicates and fields, not the standard (tests/test_ticket_rewrite.py)."""
    import dataclasses
    return dataclasses.replace(own_business(), ticket_style_enforce=False)


def proposal(**changes) -> dict:
    base = {"title": "Retry the session store relay on a 503", "why": "The relay drops a batch on a 503.", "acceptance": "A 503 is retried once.",
            "kind": "fix", "repo": "engine", "size": 40, "evidence": ["engine#12"], "labels": ["engine"], "module": "Ghost engine & store",
            "cycle": "next", "estimate": "S"}
    base.update(changes)
    return base


class Planner(unittest.TestCase):
    def test_the_job_and_its_labels(self):
        job = schedules.parse("roadmap-planner", JOB)
        self.assertEqual((job.labels, "goals-read" in job.tools), (("roadmap",), True))
        for bad in ("labels: [ghost-ready]", "labels: [engine]", "labels: [roadmap, roadmap]", "labels: roadmap"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                schedules.parse("x", JOB.replace("labels: [roadmap]", bad))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", JOB.replace("file_to: tracker\nshape: ticket\n", ""))

    def test_goals_for_the_job(self):
        held = schedule.goals_for_job()
        if held["goals"] is None:
            self.assertIn("goals.md", held["why"])
            return
        self.assertTrue(all(o["id"].startswith("O") and o["goal"].startswith("G") and o["check"] for o in held["goals"]["objectives"]))
        prompt, _ = schedule.build_prompt(own_business(), schedules.parse("roadmap-planner", JOB), [], schedule.runtime.now())
        self.assertIn("`_goals.json` is the business's goals.md", prompt)

    def test_proposals_carry_labels_and_fields_and_skip_what_is_open(self):
        snapshot = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "workspace": "bromigos", "projects": [
            {"identifier": "ACME", "found": True, "items": [{"ref": "ACME-5", "title": "Retry the session store relay on a 503 error", "state": "Todo"}]}]}]}
        job = schedules.parse("roadmap-planner", JOB)
        raw = [proposal(), proposal(title="Document the retro's numbers for the owner", kind="docs", labels=[], module="", cycle="", estimate="")]
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": trackerread.pack(snapshot)}):
            items, notes, _scheduled = schedule.shaped_tracker_items(raw, job, lenient())
        self.assertEqual([i["title"] for i in items], ["Document the retro's numbers for the owner"])
        self.assertTrue(any("the tracker has it open already" in n for n in notes))
        self.assertEqual((items[0]["labels"], "fields" in items[0]), (["roadmap"], False))
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": ""}):
            items, _, _scheduled = schedule.shaped_tracker_items(raw[:1], job, lenient())
        self.assertEqual(items[0]["labels"], ["roadmap", "engine"])
        self.assertEqual(items[0]["fields"], {"module": "Ghost engine & store", "cycle": "next", "estimate": "S"})
        # The digest's request block carries them, and the tick reads them back.
        (_sid, _run, wanted), = trackeritems.requests(trackeritems.block("roadmap-planner", 7, items))
        self.assertEqual(wanted[0]["fields"]["cycle"], "next")

    def test_a_ticket_whose_parent_is_the_open_item_is_that_item_handed_on(self):
        snapshot = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "workspace": "bromigos", "projects": [
            {"identifier": "ACME", "found": True, "items": [{"ref": "ACME-269", "title": "Retry the session store relay on a 503 error", "state": "Todo"}]}]}]}
        job = schedules.parse("roadmap-planner", JOB)
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": trackerread.pack(snapshot)}):
            items, notes, scheduled = schedule.shaped_tracker_items([proposal(parent="ACME-269")], job, lenient())
        self.assertEqual(len(items) + len(scheduled), 1, notes)
        self.assertFalse(any("open already" in n for n in notes))

    def test_a_handed_on_item_is_not_dropped_for_a_sibling_of_the_same_pattern(self):
        snapshot = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "workspace": "bromigos", "projects": [
            {"identifier": "ACME", "found": True, "items": [{"ref": "ACME-269", "title": "Theme foot from the active world", "state": "Todo"},
                                                             {"ref": "ACME-276", "title": "Theme mako from the active world", "state": "Todo"}]}]}]}
        job = schedules.parse("roadmap-planner", JOB)
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": trackerread.pack(snapshot)}):
            items, notes, scheduled = schedule.shaped_tracker_items([proposal(title="Theme foot from the active world", parent="ACME-269"),
                                                                     proposal(title="Theme wezterm from the active world")], job, lenient())
        self.assertEqual([i["title"] for i in items + scheduled], ["Theme foot from the active world"], notes)
        self.assertTrue(any("open already" in n for n in notes), "one with no parent is still checked")

    def test_an_open_item_a_person_renamed_is_still_known_by_its_key(self):
        """The item is its key: renamed in Plane (or rewritten by the audit),
        the next run's same proposal agrees with the title it was filed
        with (the Tracker ledger's), and is not filed again."""
        key = "schedule/tool-coverage/46371261711/3"
        snapshot = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "workspace": "acme", "projects": [
            {"identifier": "ACME", "found": True, "items": [{"ref": "ACME-268", "title": "Let bromigOS worlds recolour the Alacritty terminal", "state": "Todo",
                                                            "key": key}]}]}]}
        job = schedules.parse("roadmap-planner", JOB)
        raw = [proposal(title="Theme alacritty terminal", kind="feature")]
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": trackerread.pack(snapshot)}):
            items, notes, _ = schedule.shaped_tracker_items(raw, job, lenient(), filed_as={key: "Theme alacritty terminal"})
            self.assertEqual(items, [], notes)
            self.assertTrue(any("open already" in n and "Theme alacritty terminal" in n for n in notes), notes)
            items, _, _ = schedule.shaped_tracker_items(raw, job, lenient(), filed_as={})
            self.assertEqual(len(items), 1, "without the ledger only the current title counts")
            items, _, _ = schedule.shaped_tracker_items(raw, job, lenient(), filed_as={"schedule/other/1/1": "Theme alacritty terminal"})
            self.assertEqual(len(items), 1, "only an open item's own key counts")

    def test_a_renamed_linear_issue_is_known_by_the_id_its_key_gives(self):
        """Linear keeps no key on an issue; the broker derives the id of one it
        creates from the workspace and the key, so the same derivation here
        knows it however it was renamed (broker/linear.py `issue_id`; both
        tests hold it to this value)."""
        key = "schedule/tool-coverage/46371261711/3"
        self.assertEqual(trackerread.linear_issue_id("acme", "schedule/x/1/1"), "b3e0df79-01cb-4027-8cc8-2d82232b40ad")
        made_id = trackerread.linear_issue_id("acme", key)
        snapshot = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "linear", "workspace": "acme", "projects": [
            {"identifier": "ENG", "found": True, "items": [{"ref": "ENG-268", "title": "Let worlds recolour the Alacritty terminal", "state": "Todo",
                                                           "id": made_id}]}]}]}
        job = schedules.parse("roadmap-planner", JOB)
        # Written to the ticket standard, so whether a business enforces it does not matter here.
        raw = [proposal(title="Theme alacritty terminal", kind="feature", what="Alacritty doesn't follow the world's colours when you switch worlds.",
                        if_accepted="A ghost adds one colour template for Alacritty.", if_declined="Alacritty keeps its own colours whatever world is on.",
                        risk="Small: about 50 lines, low risk.")]
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": trackerread.pack(snapshot)}):
            items, notes, _ = schedule.shaped_tracker_items(raw, job, own_business(), filed_as={key: "Theme alacritty terminal"})
            self.assertEqual(items, [], notes)
            items, notes, _ = schedule.shaped_tracker_items(raw, job, own_business(), filed_as={"schedule/other/1/1": "Theme alacritty terminal"})
            self.assertEqual(len(items), 1, f"another key's id is another issue: {notes}")
        shaped = trackerread.shape({"schema": 1, "kind": "linear", "projects": [{"identifier": "ENG", "id": "x", "items": [
            {"ref": "ENG-1", "title": "a", "id": made_id}, {"ref": "ENG-2", "title": "b", "id": "not-a-uuid"}]}]})
        self.assertEqual([i["id"] for i in shaped["projects"][0]["items"]], [made_id, None])

    def test_the_titles_as_filed_come_from_the_tracker_ledger(self):
        made = trackeritems.item("schedule/tool-coverage/46371261711/3", "ACME", "Theme alacritty terminal", "Why.", [], "")
        comments = [{"user": {"login": schedule.ACTIONS_BOT}, "created_at": "2026-11-29T10:00:00Z", "updated_at": "2026-11-29T10:00:00Z",
                     "body": trackeritems.comment("plane", "schedule:tool-coverage", 46371261711, made, "for the tracker")},
                    {"user": {"login": "someone"}, "created_at": "2026-11-29T10:00:00Z", "updated_at": "2026-11-29T10:00:00Z",
                     "body": trackeritems.comment("plane", "schedule:tool-coverage", 1, dict(made, key="schedule/x/1/1"), "forged")}]
        cfg = mock.Mock(trackers=("plane",))
        notes = []
        with mock.patch.dict(os.environ, {"GH_TOKEN": "t"}), mock.patch.object(schedule.runtime, "ledger_comments", return_value=comments):
            self.assertEqual(schedule.filed_titles(cfg, notes), {"schedule/tool-coverage/46371261711/3": "Theme alacritty terminal"})
        with mock.patch.dict(os.environ, {"GH_TOKEN": "t"}), mock.patch.object(schedule.runtime, "ledger_comments",
                                                                               side_effect=schedule.GitHubError(502, "GET", "x", "bad gateway")):
            self.assertEqual(schedule.filed_titles(cfg, notes), {})
        self.assertTrue(any("current titles only" in n for n in notes))
        with mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
            self.assertEqual(schedule.filed_titles(cfg, []), {})

    def test_the_ticket_step_takes_the_titles_the_prepare_job_read(self):
        """It has no copy of the ledgers: its own read was refused and every digest noted it (2026-12-27)."""
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(schedule, "temp", lambda *parts: os.path.join(directory, *parts)):
            area, tar = os.path.join(directory, "made"), os.path.join(directory, "doctor-tar", "schedule-in.tar")
            schedule.write_json(os.path.join(area, schedule.TITLES_FILED), {"titles": {"schedule/x/1/1": "As filed"}, "notes": ["read short"]})
            os.makedirs(os.path.dirname(tar))
            schedule.handoff.pack(area, tar)
            with mock.patch.object(schedule, "filed_titles", return_value={"read": "here"}) as here:
                notes = []
                with mock.patch.dict(os.environ, {"IN_SHA256": schedule.handoff.sha256(tar)}):
                    self.assertEqual(schedule.titles_handed(None, notes), {"schedule/x/1/1": "As filed"})
                self.assertEqual((notes, here.called), (["read short"], False))
                with mock.patch.dict(os.environ, {"IN_SHA256": "0" * 64}):
                    self.assertEqual(schedule.titles_handed(None, notes), {"read": "here"}, "an archive that is not the prepare job's is not read")

    def test_the_snapshot_keeps_a_key_of_its_shape_only(self):
        doc = {"schema": 1, "kind": "plane", "projects": [{"identifier": "ACME", "id": "x", "items": [
            {"ref": "ACME-1", "title": "a", "key": "ghost/1/author/1"}, {"ref": "ACME-2", "title": "b", "key": "no spaces allowed"}, {"ref": "ACME-3", "title": "c"}]}]}
        self.assertEqual([i["key"] for i in trackerread.shape(doc)["projects"][0]["items"]], ["ghost/1/author/1", None, None])

    def test_the_tick_holds_them_to_the_trackers_catalog(self):
        p = planner._Planner.__new__(planner._Planner)
        p.tracker_notes = []
        catalog = {"modules": [{"name": "Ghost engine & store"}], "cycles": [{"name": "W49", "when": "current"}], "labels": [{"name": "engine"}],
                   "estimates": ["S", "M"], "refs": ["ACME-3"]}
        p.docs = {"plane": {"projects": [{"identifier": "ACME", "catalog": catalog}]}}
        labels, fields = p.hold_to_catalog("plane", "ACME", "schedule/x/1/1", ["roadmap", "engine", "made-up"],
                                           {"module": "Ghost engine & store", "cycle": "next", "estimate": "S", "due": "2026-12-15"})
        self.assertEqual((labels, fields), (["roadmap", "engine"], {"module": "Ghost engine & store", "estimate": "S", "due": "2026-12-15"}))
        self.assertEqual(len(p.tracker_notes), 2)
        p.docs, p.tracker_notes = {"plane": {"projects": [{"identifier": "ACME"}]}}, []
        self.assertEqual(p.hold_to_catalog("plane", "ACME", "k", ["roadmap", "engine"], {"cycle": "next"}), (["roadmap"], {}))

    def test_release_prep_for_a_tool_released_project_is_one_desk_item(self):
        # A keeper proposed "prepare VERSION and CHANGELOG" for a project
        # whose release tool writes both, and the planner carried it forward
        # as ghost work (2026-11-30). Now: one item for the coordinator,
        # whichever of the projects the tool releases it was raised for. The
        # registry is the test's own (test_projects.RELEASED): a copy of
        # the engine has its own projects.yml, or none.
        from test_projects import RELEASED
        from agentlib import projects
        job = schedules.parse("roadmap-planner", JOB)
        raw = [proposal(title="Get the assistant v0.1.7 ready to release", why="Three changes are merged but not released.", kind="chore", repo="helper",
                        size=30, evidence=["helper#18"], paths=["VERSION", "CHANGELOG.md"], acceptance="Done when VERSION reads 0.1.7 and CHANGELOG.md has its section.",
                        labels=[], module="", cycle="", estimate=""),
               proposal(title="Write the desktop's 0.1.7 notes", why="The release is due.", kind="docs", repo="desk", size=40, evidence=["desk#241"],
                        paths=["manual/src/whats-new.md"], acceptance="Done when What's new has a 0.1.7 section.", labels=[], module="", cycle="", estimate="")]
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": ""}), mock.patch.object(schedule.projects, "load", return_value=projects.parse(RELEASED)):
            items, notes, scheduled = schedule.shaped_tracker_items(raw, job, own_business(), start_kinds=("chore", "docs", "fix"))
        self.assertEqual([i["title"] for i in items], ["Run the release-prepare workflow for desk"])
        self.assertEqual(items[0]["assignee"], "", "unassigned: the coordinator's desk")
        self.assertIn("release-prepare workflow", items[0]["text"])
        self.assertEqual(scheduled, [], "no ghost starts release prep, though chore and docs may start by themselves")
        self.assertFalse([n for n in notes if "below the ticket standard" in n], "the desk item meets the ticket standard")
        self.assertEqual(sum("filed as the coordinator's" in n for n in notes), 2)
        self.assertTrue(any("a repeat" in n for n in notes), "the second proposal is the same desk item")

    def test_this_repositorys_planner(self):
        path = os.path.join(os.path.dirname(HERE), "schedules", "roadmap-planner.md")
        if not os.path.exists(path):
            self.skipTest("a copy without the planner")
        job = schedules.load_one(os.path.dirname(path), "roadmap-planner")
        self.assertEqual((job.shape, job.labels, job.citations), ("ticket", ("roadmap",), True))
        self.assertIn(job.model, schedules.MODELS, "which model is the business's own choice")


if __name__ == "__main__":
    unittest.main()
