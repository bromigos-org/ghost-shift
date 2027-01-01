"""A lane checked again (docs/lead.md): proposals filed before triage that
still wait in the owner's intake get their lane by the same code, and a
triaged proposal whose lane policy.yml now decides differently is moved;
each change is written down once, first, and the tracker hears of it from
that line with one plain comment. Business-neutral fixtures only."""

import os
import unittest
from unittest import mock

import fake_github as fx
import test_ghost_tickets as gt
import test_triage as tt
import test_triage_lead as tl
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
from agentlib import config, ghosttickets, planner, policy as policies, trackeritems, triage


def old_line(made_key, kind="deps-major", lane=None, rule="always_ask.deps-major", title="Upgrade the parser library to its next major", at=None):
    """A Ghost tickets line as filed into the tracker (before triage: no lane)."""
    block = {"kind": kind, "max_changed_lines": 400, "paths": ["src/parser.py"], "size": 40, "title": title, "source": "author", "ghost": "fandroid",
             "role": "coder", "session": "", "where": "plane"}
    if lane:
        block["lane"] = lane
    return fx.comment(ghosttickets.comment(made_key, "app", 0, "propose", rule, ("app", 7), 1, fx.TICK_RUN, block, "n"), user=ACTIONS_BOT,
                      at=at or fx.ago(hours=5))


def tracker_line(made_key, intake=True):
    made = trackeritems.item(made_key, "OPS", "Upgrade the parser library to its next major", "Why.", [], "", None, intake=intake, ghost="fandroid")
    return fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(hours=5))


def lane_line(made_key, lane, was="", why="it is a kind of change the coordinator handles (deps-major)", at=None):
    return fx.comment(triage.lane_comment(made_key, lane, was, fx.TICK_RUN, why), user=ACTIONS_BOT, at=at or fx.ago(hours=1))


class Ledger(unittest.TestCase):
    def test_lines_round_trip_and_the_newest_is_the_lane(self):
        lines = triage.lane_lines([lane_line("ghost/1/author/1", "coordinator", at=fx.ago(hours=3)),
                                   lane_line("ghost/1/author/1", "owner", "coordinator", "now the owner's", at=fx.ago(hours=1))], ACTIONS_BOT)
        self.assertEqual([(l["lane"], l["was"]) for l in lines], [("coordinator", ""), ("owner", "coordinator")])
        for bad in (("ghost/1/author/1", "owner", "owner"), ("ghost/1/author/1", "anyone", ""), ("lead/x", "owner", "")):
            with self.assertRaises(ValueError):
                triage.lane_comment(*bad, 1, "x")
        with self.assertRaises(ValueError):
            triage.lane_comment("ghost/1/author/1", "lead", "", 1, "x", "not a number")
        with self.assertRaises(ValueError):
            triage.moved_comment("ghost/1/author/1", "OPS-3", "OPS-3", 1)
        self.assertEqual(triage.lane_lines([fx.comment(triage.lane_comment("ghost/1/author/1", "owner", "", 1, "x"), user="someone")], ACTIONS_BOT), [])

    def test_the_comment_says_why_it_moved(self):
        self.assertEqual(triage.move_words("coordinator", "", "it is a release."),
                         "Moved out of the owner's intake to the coordinator: it is a release.")
        self.assertEqual(triage.move_words("owner", "lead", "it is about money"), "Moved to the owner: it is about money.")


class Rechecking(unittest.TestCase):
    setUp = tt.Planning.setUp

    def plan(self, ghost_lines=(), lanes=(), tracked=(), triaged=(), pending=(), pol=None, broker_triage=True, reviews=(), moved=(), business=tt.BUSINESS):
        self.gh.control_issues = [i for i in self.gh.control_issues if i["number"] not in (4, 8, 9, 10, 11)]   # each plan its own ledgers
        refs = {key: f"OPS-{300 + n}" for n, key in enumerate(pending)}
        doc = {**tt.BROKER, "lanes": True, "projects": [{"identifier": "OPS", "intake": [], "intake_refs": refs, "moved": list(moved), "items": []}]}
        if not broker_triage:
            doc.pop("lanes")
        self.gh.state_issue("Reviews", 4, list(reviews))
        self.gh.state_issue("Ghost tickets", 9, list(ghost_lines))
        self.gh.state_issue("Lanes", 11, list(lanes))
        self.gh.state_issue("Tracker", 8, list(tracked))
        self.gh.state_issue("Triage", 10, list(triaged))
        return planner.build_plan(config.parse(business), self.gh, NOW, 2, (), plane=doc,
                                  ghost_policy={"policy": tt.policy(lead=True) if pol is None else pol, "autostart": True})

    def relaned(self, p):
        return [(a["key"], a["was"], a["lane"]) for a in p["actions"] if a["type"] == "relane"]

    def test_a_proposal_filed_before_triage_gets_its_lane_by_the_same_code(self):
        keys = [f"ghost/{n}/author/1" for n in (11, 12, 13, 14)]
        lines = [old_line(keys[0]), old_line(keys[1], kind="migration", rule="always_ask.migration"),
                 old_line(keys[2], kind="refactor", rule="kind-unknown", title="Tidy the parser's helpers"), old_line(keys[3])]
        p = self.plan(lines, tracked=[tracker_line(k) for k in keys], pending=keys[:3])
        self.assertEqual(self.relaned(p), [(keys[0], "", "coordinator"), (keys[1], "", "owner"), (keys[2], "", "lead")],
                         "the fourth no longer waits in the intake: a person decided it")
        numbers = {a["key"]: a["number"] for a in p["actions"] if a["type"] == "relane"}
        self.assertEqual(numbers, {keys[0]: "OPS-300", keys[1]: "", keys[2]: "OPS-302"}, "the number it had, for one that moves out of the intake")

    def test_the_change_is_written_once_and_the_tracker_told_from_it(self):
        key = "ghost/11/author/1"
        p = self.plan([old_line(key)], lanes=[lane_line(key, "coordinator")], tracked=[tracker_line(key)], pending=[key])
        self.assertEqual(self.relaned(p), [], "written down: not decided again")
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("lane/")]
        self.assertEqual((update["item"], update["lane"], update["as"], update["state"]), (f"key:{key}", "for:coordinator", "fandroid", ""))
        self.assertEqual(update["text"], "Moved out of the owner's intake to the coordinator: it is a kind of change the coordinator handles (deps-major).")
        self.assertEqual(update["intake_copy"], "keep", "by default the intake copy stays, so its number still leads to the item")
        p = self.plan([old_line(key)], lanes=[lane_line(key, "coordinator")], tracked=[tracker_line(key)], pending=[key],
                      business=tt.BUSINESS.replace("    proposals: intake\n", "    proposals: intake\n    moved_from_intake: remove\n"))
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("lane/")]
        self.assertEqual(update["intake_copy"], "remove")

    def test_both_numbers_are_written_down_once_the_move_is_done(self):
        key = "ghost/11/author/1"
        asked = fx.comment(triage.lane_comment(key, "coordinator", "", fx.TICK_RUN, "a release", "OPS-303"), user=ACTIONS_BOT, at=fx.ago(hours=1))
        p = self.plan([old_line(key)], lanes=[asked], tracked=[tracker_line(key)], moved=[{"key": key, "from": "OPS-303", "to": "OPS-310"}])
        (found,) = [a for a in p["actions"] if a["type"] == "lane_moved"]
        self.assertEqual((found["key"], found["number"], found["new_number"]), (key, "OPS-303", "OPS-310"))
        done = fx.comment(triage.moved_comment(key, "OPS-303", "OPS-310", fx.TICK_RUN), user=ACTIONS_BOT, at=fx.ago(minutes=10))
        p = self.plan([old_line(key)], lanes=[asked, done], tracked=[tracker_line(key)], moved=[{"key": key, "from": "OPS-303", "to": "OPS-310"}])
        self.assertEqual([a for a in p["actions"] if a["type"] == "lane_moved"], [], "once")
        p = self.plan([old_line(key)], tracked=[tracker_line(key)], moved=[{"key": key, "from": "OPS-303", "to": "OPS-310"}])
        self.assertEqual([a for a in p["actions"] if a["type"] == "lane_moved"], [], "only a move the tick asked for")
        lines = triage.lane_lines([asked, done], ACTIONS_BOT)
        self.assertEqual([(l.get("from"), l.get("to")) for l in lines], [("OPS-303", None), ("OPS-303", "OPS-310")])
        self.assertEqual(self.relaned(self.plan([old_line(key)], lanes=[asked, done], tracked=[tracker_line(key)])), [],
                         "the move's own line is not a lane: the proposal stays the coordinator's")

    def test_one_that_stays_the_owners_is_written_down_and_left_in_his_intake(self):
        key = "ghost/12/author/1"
        p = self.plan([old_line(key, kind="migration")], lanes=[lane_line(key, "owner", why="it is a kind of change only you decide (migration)")],
                      tracked=[tracker_line(key)], pending=[key])
        self.assertEqual(([u for u in p["plane_updates"] if u["key"].startswith("lane/")], self.relaned(p)), ([], []))

    def test_a_policy_change_moves_a_triaged_proposal(self):
        key = f"ghost/{self.run}/author/1"
        entry = gt.request_line(gt.items(gt.proposal("Upgrade the parser library to its next major", kind="deps-major", paths=["src/parser.py"])))
        line = old_line(key, lane="coordinator")
        self.assertEqual(self.relaned(self.plan([line], tracked=[tracker_line(key, intake=False)], reviews=[entry])), [], "unchanged: nothing")
        stricter = policies.parse(tt.POLICY + tt.TRIAGE.format(lead="true").replace("kinds: [deps-major, release]", "kinds: [release]"))
        p = self.plan([line], tracked=[tracker_line(key, intake=False)], reviews=[entry], pol=stricter)
        self.assertEqual(self.relaned(p), [(key, "coordinator", "lead")], "deps-major is no longer the coordinator's: a routine proposal")

    def test_what_is_never_moved(self):
        key = "ghost/11/author/1"
        self.assertEqual(self.relaned(self.plan([old_line(key)], tracked=[tracker_line(key)], pending=[key], triaged=[tl.triage_line(key)])), [],
                         "the lead decided it")
        self.assertEqual(self.relaned(self.plan([old_line(key)], tracked=[], pending=[key])), [], "not an item the system made")
        self.assertEqual(self.relaned(self.plan([old_line(key)], tracked=[tracker_line(key)], pending=[key], broker_triage=False)), [],
                         "a broker that does not move between lanes: nothing written it could not carry out")
        self.assertEqual(self.relaned(self.plan([old_line(key)], tracked=[tracker_line(key)], pending=[key], pol=policies.parse(tt.POLICY))), [],
                         "no triage")
        self.assertEqual(self.relaned(self.plan([old_line(key, lane="coordinator")], tracked=[tracker_line(key)], pending=[key])), [],
                         "triaged long ago: its fields are gone")

    def test_at_most_a_ticks_worth(self):
        keys = [f"ghost/{n}/author/1" for n in range(20, 20 + planner.GHOST_PER_TICK + 2)]
        p = self.plan([old_line(k) for k in keys], tracked=[tracker_line(k) for k in keys], pending=keys)
        self.assertEqual(len(self.relaned(p)), planner.GHOST_PER_TICK)
        self.assertTrue(any("next tick" in note for note in p["ghost_notes"]))

    def test_moved_to_the_lead_it_waits_for_the_lead(self):
        key = f"ghost/{self.run}/author/1"
        entry = gt.request_line(gt.items(gt.proposal("Tidy the parser's helpers", kind="refactor", paths=["src/parser.py"])))
        p = self.plan([old_line(key, kind="refactor", rule="kind-unknown", title="Tidy the parser's helpers")], lanes=[lane_line(key, "lead")],
                      tracked=[tracker_line(key)], pending=[key], reviews=[entry])
        self.assertEqual([e["key"] for e in p["lead_queue"]], [key])

    def test_a_ticket_recovered_late_still_reaches_the_lead(self):
        """Refused for a count weeks ago and filed today: its request is older than any other's that is read, and the lead reads it all the same."""
        key = f"ghost/{self.run}/author/1"
        days = planner.LEDGER_WINDOW_DAYS + 3
        entry = gt.request_line(gt.items(gt.proposal("Tidy the parser's helpers", kind="refactor", paths=["src/parser.py"])), at=fx.ago(days=days))
        line = old_line(key, kind="refactor", lane="lead", rule="recovered.ghost.per_day", title="Tidy the parser's helpers")
        self.assertEqual([e["key"] for e in self.plan([line], tracked=[tracker_line(key)], reviews=[entry])["lead_queue"]], [key])
        old = old_line(key, kind="refactor", lane="lead", rule="kind-unknown", title="Tidy the parser's helpers", at=fx.ago(days=days))
        self.assertEqual(self.plan([old], tracked=[tracker_line(key)], reviews=[entry])["lead_queue"], [], "decided long ago: as before")


class Acting(unittest.TestCase):
    def test_the_line_and_nothing_else(self):
        gh, control = FakeGitHub(), FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [{"type": "relane", "repo": "app", "key": "ghost/1/author/1", "lane": "coordinator", "was": "", "reason": "a release",
                                    "why": "its lane is decided again"}]})
        self.assertEqual(actor.failed, 0, actor.results)
        (line,) = triage.lane_lines([fx.comment(entry[3], user=ACTIONS_BOT) for entry in control.did("comment")], ACTIONS_BOT)
        self.assertEqual((line["key"], line["lane"], line["was"]), ("ghost/1/author/1", "coordinator", ""))
        self.assertEqual(gh.log, [])


if __name__ == "__main__":
    unittest.main()
