"""The goal keeper (docs/goals.md, "The goal keeper"; agentlib/goalkeeper.py):
its measures and schedule keys, the numbers code counts, the plan (biggest
gap, work in flight, room, narrowing), the hold on the model's tickets, and
the file job sending them the ghost tickets' way.

    python3 -m unittest test_goalkeeper     (from tests/)
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import schedule as sched  # noqa: E402
from agentlib import goalkeeper as gk, scheduledraft, schedules  # noqa: E402

NOW = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB = """---
name: Goal keeper
when: daily 06:20
tools: [github-read, tracker-read, goals-read]
may_file: 3
file_to: tracker
shape: ticket
citations: true
goals: keep
goal_checks:
  O1: merged app in 7d at least 4
  O2: green app,site at least all
---
Draft the tickets today's plan allows, for its objective only.
"""
OBJECTIVES = [{"id": "O1", "text": "Ship weekly", "check": "four merges a week"}, {"id": "O2", "text": "CI stays green", "check": "every repository green"},
              {"id": "O3", "text": "Docs follow features", "check": "no feature without its doc"}]


def iso(delta_days: float) -> str:
    return (NOW - timedelta(days=delta_days)).isoformat().replace("+00:00", "Z")


def repos(merged=1, site_red=True, flying_issue=False) -> dict:
    app = {"closed_in_last_14_days": [{"number": n, "merged_at": iso(1)} for n in range(merged)] + [{"number": 99, "merged_at": iso(10)}],
           "default_branch_runs": [{"workflow": "ci", "status": "completed", "conclusion": "success"}],
           "open_issues": [{"number": 7, "title": "Speed up releases", "body": "Kind: fix; goal O1" if flying_issue else "", "labels": [], "url": "u7"}],
           "open_pull_requests": []}
    site = {"closed_in_last_14_days": [], "open_issues": [], "open_pull_requests": [],
            "default_branch_runs": [{"workflow": "ci", "status": "completed", "conclusion": "failure" if site_red else "success"},
                                    {"workflow": "ci", "status": "completed", "conclusion": "success"}]}
    return {"app": app, "site": site}


def tracker(*items) -> dict:
    return {"schema": 1, "trackers": [{"kind": "plane", "projects": [{"identifier": "ABC", "found": True, "items": list(items)}]}]}


def ticket(**changes) -> dict:
    base = {"title": "Release the app every Tuesday", "why": "Merges wait a week.", "acceptance": "Done when four merges land in a week.",
            "kind": "chore", "repo": "app", "size": 40, "evidence": ["app#7"]}
    base.update(changes)
    return base


class Measures(unittest.TestCase):
    def test_lines_parse_strictly(self):
        check = gk.parse_check("digests  docs-keeper,os-scout in 7d at least all")
        self.assertEqual((check.kind, check.names, check.days, check.target), ("digests", ("docs-keeper", "os-scout"), 7, None))
        self.assertEqual(gk.parse_check("open tracker label bug at most 2").label, "bug")
        self.assertTrue(gk.parse_check("green any at least all").names == ("any",))
        for bad in ("digests any in 7d at least 1", "merged app in 30d at least 1", "merged app at least 3", "open any,app label x at most 1",
                    "green tracker at least 1", "count the merges", "merged app in 7d at most 3", 7):
            with self.assertRaises(gk.CheckError, msg=bad):
                gk.parse_check(bad)
        with self.assertRaises(gk.CheckError):
            gk.parse_checks({"G1": "merged app in 7d at least 1"})
        self.assertEqual([key for key, _ in gk.parse_checks({"O10": "green any at least all", "O2": "green any at least 1"})], ["O2", "O10"])

    def test_the_schedule_keys(self):
        job = schedules.parse("goal-keeper", JOB)
        self.assertEqual((job.goals, [key for key, _ in job.goal_checks]), ("keep", ["O1", "O2"]))
        for old, new in (("tools: [github-read, tracker-read, goals-read]", "tools: [github-read, goals-read]"), ("may_file: 3", "may_file: 11"),
                         ("citations: true\n", ""), ("goals: keep", "goals: yes"), ("O1: merged app in 7d at least 4", "O1: merged app"),
                         ("shape: ticket\n", "")):
            with self.assertRaises(schedules.ScheduleError, msg=new):
                schedules.parse("goal-keeper", JOB.replace(old, new))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", JOB.replace("goals: keep\n", ""))      # goal_checks without goals: keep

    def test_this_businesss_job_and_the_template_load(self):
        if os.path.exists(os.path.join(ROOT, "schedules", "goal-keeper.md")):
            # A copy for another business keeps its own jobs, or none (tests/make_copy.py).
            own = schedules.load_one(os.path.join(ROOT, "schedules"), "goal-keeper")
            self.assertEqual((own.goals, bool(own.goal_checks), own.may_file <= gk.MAX_TICKETS), ("keep", True, True))
        template = schedules.parse("goal-keeper", scheduledraft.template_text("goal-keeper", ROOT))
        self.assertEqual((template.goals, template.goal_checks, template.category), ("keep", (), "keeper"))

    def test_a_copy_is_inert(self):
        _path, made = scheduledraft.screen_text("duplicate_job", {"job": "goal-keeper", "new_id": "goal-keeper-2", "name": "Goal keeper 2", "to": {}}, JOB)
        copy = schedules.parse("goal-keeper-2", made)
        self.assertEqual((copy.goals, copy.goal_checks, copy.may_file), ("", (), 0))


class Numbers(unittest.TestCase):
    def numbers(self, **kwargs):
        return gk.numbers(schedules.parse("goal-keeper", JOB).goal_checks, OBJECTIVES, repos(**kwargs), [], NOW)

    def test_each_measure_counts(self):
        out = {e["id"]: e for e in self.numbers()["objectives"]}
        self.assertEqual((out["O1"]["value"], out["O1"]["target"], out["O1"]["gap"]), (1, 4, 0.75))       # the 10-day-old merge is outside 7d
        self.assertEqual((out["O2"]["value"], out["O2"]["target"], out["O2"]["gap"]), (1, 2, 0.5))        # site's latest ci run failed
        self.assertEqual((out["O3"]["value"], out["O3"]["gap"]), (None, None))
        self.assertIn("no number", out["O3"]["why"])
        digests = [{"labels": ["digest", "schedule:docs-keeper"], "created_at": iso(2)}, {"labels": ["schedule:os-scout"], "created_at": iso(9)}]
        counted = gk.measure(gk.parse_check("digests docs-keeper,os-scout in 7d at least all"), {}, digests, NOW)
        self.assertEqual((counted["value"], counted["target"]), (1, 2))
        labelled = {"app": {"open_issues": [{"labels": ["Bug"]}, {"labels": []}], "open_pull_requests": [{"labels": ["bug"]}]}}
        self.assertEqual(gk.measure(gk.parse_check("open app label bug at most 0"), labelled, [], NOW)["value"], 2)
        self.assertEqual(gk.gap(2, 0, True), 1.0)
        missing = gk.measure(gk.parse_check("merged gone in 7d at least 1"), {}, [], NOW)
        self.assertEqual((missing["value"], missing["missing"]), (0, ["gone"]))

    def test_what_is_in_flight_is_held_to_the_work_slots(self):
        """Three in flight stopped five of six runs from 16 to 21 December 2026."""
        held = gk.numbers(schedules.parse("goal-keeper", JOB).goal_checks, OBJECTIVES, repos(), [], NOW)
        flying = [{"ref": f"ABC-{n}", "title": "Tag releases", "labels": ["goal:O1"], "text": ""} for n in range(1, 6)]
        today = gk.plan(held, tracker(*flying), 10, 24)
        self.assertEqual((today["mode"], today["room"]), ("file", 10))
        self.assertEqual(gk.plan(held, tracker(*flying), 10, 8)["room"], 8 - today["objectives"][0]["in_flight"], "never more in flight than slots")
        full = gk.plan(held, tracker(*flying), 10, 5)
        self.assertEqual((full["mode"], full["room"]), ("narrow", 1))
        kept, notes = gk.hold([ticket(goal="O1")], full)
        self.assertEqual(kept, [])
        self.assertIn("as many items in flight as there are work slots (5)", notes[0])

    def test_names_of(self):
        self.assertEqual(gk.names_of("Kind: fix; goal O3", "Objective: o12", labels=["goal:O4", "goal:x", "bug"]), {"O3", "O12", "O4"})
        self.assertEqual(gk.names_of("Go to O3 and the goalpost O2"), set())


class Plan(unittest.TestCase):
    def test_the_biggest_gap_with_room(self):
        held = gk.numbers(schedules.parse("goal-keeper", JOB).goal_checks, OBJECTIVES, repos(flying_issue=True), [], NOW)
        today = gk.plan(held, tracker({"ref": "ABC-1", "title": "Tag releases", "labels": ["goal:O1"], "text": ""}), 3, 3)
        self.assertEqual((today["target"], today["mode"], today["room"], today["parents"]), ("O1", "file", 1, ["ABC-1"]))
        o1 = today["objectives"][0]
        self.assertEqual(([f["ref"] for f in o1["tracker_items"]], [f["ref"] for f in o1["github"]], o1["in_flight"]), (["ABC-1"], ["app#7"], 2))
        self.assertIn("Today: up to 1 ticket(s) for O1", gk.render(today))
        self.assertIn("| O3: Docs follow features | no number: goal_checks gives this objective no measure |", gk.render(today))

    def test_narrow_when_the_cap_is_reached_and_nothing_when_all_met(self):
        held = gk.numbers(schedules.parse("goal-keeper", JOB).goal_checks, OBJECTIVES, repos(), [], NOW)
        flying = [{"ref": f"ABC-{n}", "title": "x", "labels": [], "text": "goal O1"} for n in range(3)]
        today = gk.plan(held, tracker(*flying), 3, 3)
        self.assertEqual((today["target"], today["mode"], today["room"]), ("O1", "narrow", 1))
        met = gk.numbers(schedules.parse("goal-keeper", JOB).goal_checks, OBJECTIVES, repos(merged=5, site_red=False), [], NOW)
        self.assertEqual((gk.plan(met, tracker(), 3, 3)["target"], gk.plan(met, tracker(), 3, 3)["why"]), ("", "every objective with a number meets its target"))
        none = gk.numbers((), OBJECTIVES, {}, [], NOW)
        self.assertIn("no objective has a number yet", gk.plan(none, None, 3, 3)["why"])

    def test_ties_go_to_fewer_in_flight_and_a_tracker_measure_counts_at_plan_time(self):
        checks = gk.parse_checks({"O1": "open tracker label bug at most 0", "O2": "open tracker label debt at most 0"})
        held = gk.numbers(checks, OBJECTIVES[:2], {}, [], NOW)
        items = [{"ref": "ABC-1", "labels": ["bug"], "title": "a", "text": "goal O1"}, {"ref": "ABC-2", "labels": ["debt"], "title": "b", "text": ""}]
        today = gk.plan(held, tracker(*items), 3, 3)
        self.assertEqual([(e["id"], e["value"], e["gap"]) for e in today["objectives"]], [("O1", 1, 1.0), ("O2", 1, 1.0)])
        self.assertEqual((today["target"], today["room"]), ("O2", 3))
        self.assertEqual(gk.plan(held, None, 3, 3)["target"], "")


class Hold(unittest.TestCase):
    TODAY = {"target": "O1", "mode": "file", "room": 2, "parents": ["ABC-1"], "why": "x",
             "objectives": [{"id": "O1", "text": "Ship weekly.", "value": 1, "target": 4, "measure": "merged app in 7d at least 4"}]}

    def test_only_the_plans_tickets_each_naming_its_objective_and_number(self):
        raw = [ticket(), ticket(title="Fix the docs", goal="O3"), ticket(title="Split the release job", parent="ABC-9"),
               ticket(title="Split the tag step", parent="ABC-1", labels=["release"]), ticket(title="One too many")]
        kept, notes = gk.hold(raw, self.TODAY)
        self.assertEqual([t["title"] for t in kept], ["Release the app every Tuesday", "Split the tag step"])
        self.assertTrue(kept[0]["why"].startswith("It serves goal O1 (Ship weekly). Its check stands at 1 of 4 (merged app in 7d at least 4)"))
        self.assertEqual((kept[0]["goal"], kept[0]["labels"], kept[1]["labels"]), ("O1", ["goal:O1"], ["goal:O1", "release"]))
        self.assertEqual(len(notes), 3)
        self.assertTrue(any("aims at O3" in n for n in notes) and any("not an item in flight" in n for n in notes) and any("room of 2" in n for n in notes))

    def test_narrow_needs_a_parent_and_no_room_files_nothing(self):
        kept, notes = gk.hold([ticket(), ticket(title="A part", parent="ABC-1")], dict(self.TODAY, mode="narrow", room=1))
        self.assertEqual(([t["title"] for t in kept], len(notes)), (["A part"], 1))
        kept, notes = gk.hold([ticket()], dict(self.TODAY, target="", room=0, why="every objective with a number meets its target"))
        self.assertEqual(kept, [])
        self.assertIn("no ticket today (every objective with a number meets its target)", notes[0])


class FileJob(unittest.TestCase):
    """The file job holds the answer to the plan made again from the prepare
    job's archive, sends every held ticket the ghost tickets' way for a
    repository this run may file in, and opens the digest with code's table."""

    def test_plan_tickets(self):
        job = schedules.parse("goal-keeper", JOB)
        today = dict(Hold.TODAY, objectives=[dict(Hold.TODAY["objectives"][0], gap=0.75, tracker_items=[], github=[], in_flight=0)])
        answer = "Today's gap is the release cadence.\n\n```json\n" + json.dumps([ticket(), ticket(title="Fix the docs", goal="O3")]) + "\n```\n"
        seen = {}

        def shaped(raw, schedule, cfg, kinds, may_start=None, filed_as=None):
            seen.update(raw=raw, kinds=kinds, may_start=may_start)
            return [], [], raw

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        policy = mock.Mock(provenance=("schedule_filed",), start_kinds=("fix",))
        cfg = mock.Mock(people=["alice"])
        cfg.excluded_reason = lambda repo: "the control repo" if repo["name"] == "agents" else None
        with mock.patch.object(sched, "setup", lambda: (cfg, job, 0)), \
                mock.patch.object(sched.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(sched, "load_result", lambda: (answer, {"ok": True})), \
                mock.patch.object(sched, "archived_goal_plan", lambda cfg, schedule: today), \
                mock.patch.object(sched, "cite", lambda cfg, digest, notes, *a: (digest, notes)), \
                mock.patch.object(sched, "shaped_tracker_items", shaped), \
                mock.patch.object(sched, "filed_titles", lambda cfg, notes: {}), \
                mock.patch.object(sched.policies, "load", lambda: policy), \
                mock.patch.object(sched.trackeritems, "target", lambda cfg: ("plane", "ABC")), \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp, "TARGETS": "app,agents"}):
            self.assertEqual(sched.plan_tickets(), 0)
            written = sched.read_json(sched.temp("schedule-file", "tickets.json"))
        self.assertEqual([t["title"] for t in seen["raw"]], ["Release the app every Tuesday"])
        self.assertIn("anything", seen["kinds"])
        self.assertEqual([seen["may_start"]({"repo": r}) for r in ("app", "agents", "site")], [True, False, False])
        self.assertTrue(written["digest"].startswith("**Goals, as code counted them**"))
        self.assertTrue(any("aims at O3" in n for n in written["notes"]))

    def test_without_schedule_filed_they_are_tracker_items(self):
        policy = mock.Mock(provenance=("ghost_filed",))
        self.assertEqual(sched.goal_intake(schedules.parse("goal-keeper", JOB), policy, mock.Mock()), ((), None))


if __name__ == "__main__":
    unittest.main()
