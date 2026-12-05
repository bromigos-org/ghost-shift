"""Stuck is never the end: the hand-off ladder (agentlib/ladder.py; decision
20261202-210000). The owner, 2 Dec 2026: "instead of getting
stuck, it should tag a different agent with a different model to do the
work." Each stop climbs one rung: the same writer once more, another model
family on the branch, VECTOR's narrowing, a builder's ticket with the trail.
The replay is the stuck pull requests of that day (agents 651, 667, 688, 690,
702; bromigOS 312, 324, 340, 358, 360, 362; vector 39), from their own stop
words and start lines: each moves to the next rung without a person."""

import dataclasses
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import ladder, planner, unstick

import test_unstick as tu

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "fixtures", "ladder", "stuck-2026-12-02.json"), encoding="utf-8") as _handle:
    CASES = json.load(_handle)["cases"]


def line(card, move, at, klass="starts", writer="", where="issue", pr=0, request=""):
    """An Unstick ledger line as the tick writes it (`at`: fx.ago(...))."""
    repo, issue = card.split("#")
    fields = {"why": "The run stopped and the system moved it on by its ladder.", "done_when": "", "title": "", **({"writer": writer} if writer else {})}
    text = unstick.comment((repo, int(issue)), klass, move, move in unstick.RESTARTS, where, pr, request, fx.TICK_RUN, fields, None)
    return fx.comment(text, user=ACTIONS_BOT, at=at)


class Replay(unittest.TestCase):
    def test_every_stuck_pull_request_of_the_day_climbs_to_a_builder_without_a_person(self):
        self.assertEqual(len(CASES), 12)
        for case in CASES:
            klass = unstick.classify(case["stop"])
            self.assertIn(klass, ladder.CLASSES, (case["repo"], case["pr"], case["stop"][:80]))
            families = ladder.tried(case["starts"], [])
            may_write = ladder.candidates({"claude": 1, "gpt": 1}, True, True, True, False)
            steps, done, handed = [], 0, []
            while True:
                rung, family = ladder.next_rung(done, families + handed, may_write)
                steps.append((rung, family))
                if rung == "builder":
                    break
                if family:
                    handed.append(family)
                done = {"again": 1, "writer": 2, "vector": 3}[rung]
            expected = [("again", ""), ("vector", ""), ("builder", "")] if "gpt" in families else [("again", ""), ("writer", "gpt"), ("vector", ""), ("builder", "")]
            self.assertEqual(steps, expected, (case["repo"], case["pr"], families))

    def test_a_family_that_already_tried_is_never_handed_it_and_the_order_follows_the_shares_and_room(self):
        self.assertEqual(ladder.candidates({"claude": 1, "gpt": 3}, True, True, True, True), ["gpt", "claude", "lab"])
        self.assertEqual(ladder.candidates({"claude": 3, "gpt": 1}, True, False, True, False), ["claude", "gpt"], "GPT without room goes after")
        self.assertEqual(ladder.candidates({"claude": 1, "gpt": 0}, False, False, True, False), ["claude"], "no GPT where the company has none")
        self.assertEqual(ladder.next_rung(1, ["claude", "gpt"], ["claude", "gpt", "lab"]), ("writer", "lab"))
        self.assertEqual(ladder.next_rung(1, ["claude"], ["claude"]), ("vector", ""), "no other family: straight to VECTOR")

    def test_lines_before_the_ladder_are_not_rungs(self):
        early = {"repo": "agents", "issue": 556, "move": "writer", "request": "", "at": ladder.LADDER_FROM - timedelta(hours=1)}
        late = dict(early, at=ladder.LADDER_FROM + timedelta(hours=1), move="again")
        lead = dict(late, move="rule", request="d" * 32)
        self.assertEqual(ladder.rung_lines([early, late, lead], "agents", 556), [late], "VECTOR's ruling is not a rung; only its narrow or drop is")
        self.assertEqual(ladder.rung_of([late, dict(late, move="narrow")]), 3)


class Planned(unittest.TestCase):
    """The planner climbs the rungs on a stuck ticket, by its own moves."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", accounts_source="broker")
        self.stop = CASES[0]["stop"].replace("this pull request", "this issue")
        # The fixture's clock is 27 Nov 2026: the ladder's lines count from a day before it here.
        patcher = mock.patch.object(ladder, "LADDER_FROM", NOW - timedelta(days=1))
        patcher.start()
        self.addCleanup(patcher.stop)

    def stopped(self, number=12, stop=None):
        labels = (self.cfg.label("ready"), self.cfg.label("stuck"))
        self.gh.items.setdefault("app", []).append(dict(fx.issue(number, labels, user=fx.OWNER, title=tu.TITLE), body="The parser drops a line."))
        self.gh.comment_map[("app", number)] = [fx.comment(stop or self.stop + "\n\nNeeds a person: do it by hand.", user=fx.BOT, at=fx.ago(hours=5))]
        self.gh.run_ledger(*[fx.started("app", number, mode="new" if n == 0 else "fix", at=fx.ago(hours=9 - n)) for n in range(4)])

    def plan(self, requests=(), extra=tu.LADDER):
        policy = tu.pol(extra)
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def moves(self, p):
        return [a for a in p["actions"] if a["type"] == "unstick"]

    def test_rung_one_the_same_writer_once_more(self):
        self.stopped()
        (move,) = self.moves(self.plan())
        self.assertEqual((move["move"], move["reset"], move["request_id"], move["klass"]), ("again", True, "", "starts"))
        self.assertTrue(move["line"].startswith("Stopped: "))
        self.assertIn("Rung 1 of 4: the same writer tries once more", move["line"])
        self.assertIn("app", self.plan()["write_repos"])

    def test_rung_two_another_family_takes_it_with_the_hand_off_note(self):
        self.stopped()
        self.gh.state_issue("Unstick", 88, [line("app#12", "again", fx.ago(hours=2))])
        (move,) = self.moves(self.plan())
        self.assertEqual((move["move"], move["writer"], move["fields"]["writer"]), ("writer", "gpt", "gpt"))
        self.assertIn("Rung 2 of 4: GPT takes the branch", move["line"])
        self.assertTrue(move["fields"]["why"].startswith("Claude tried and stopped:"), move["fields"]["why"])

    def test_rung_three_vector_narrows_or_drops_only(self):
        self.stopped()
        self.gh.state_issue("Unstick", 88, [line("app#12", "again", fx.ago(hours=4)),
                                            line("app#12", "writer", fx.ago(hours=2), writer="gpt")])
        p = self.plan()
        self.assertEqual(self.moves(p), [], "no code move at VECTOR's rung")
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["card"], entry["moves"]), ("app#12", ["narrow", "drop"]))

    def test_rung_four_a_builder_with_the_trail(self):
        self.stopped()
        self.gh.state_issue("Unstick", 88, [line("app#12", "again", fx.ago(hours=6)),
                                            line("app#12", "writer", fx.ago(hours=4), writer="gpt"),
                                            line("app#12", "narrow", fx.ago(hours=2), request="d" * 32)])
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            p = self.plan()
        (move,) = self.moves(p)
        self.assertEqual(move["move"], "builder")
        (builder,) = [a for a in p["actions"] if a["type"] == "for_builder"]
        self.assertIn("Rung 4 of 4: a builder takes it", builder["comment"])
        (item,) = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual(item["item"]["labels"], ["for:coordinator", "repo:app"])
        text = item["item"]["text"]
        for needed in ("Why: ", "If accepted: ", "If declined: ", "Size: ", "Machine text (the trail):", "Rungs:", "What VECTOR tried:",
                       "Review findings per round:", "The last stop, verbatim:"):
            self.assertIn(needed, text)
        self.assertTrue(item["item"]["title"].startswith("Builder: "))

    def test_the_trail_links_each_work_run_names_each_model_and_lists_the_files(self):
        """The follow-up to the trail's first slice: a start names its writer's model, a `dispatched` line its work run,
        and the builder's ticket lists the pull request's changed files, at most 30."""
        from agentlib import markers
        self.gh.add_pull("app", 40, 12)
        self.stopped()
        start = markers.run_marker("start", "app", 12, fx.EPOCH, "fix", 1, "a" * 32, run=fx.TICK_RUN, family="gpt", model="gpt-6.2-sol")
        sent = markers.run_marker("dispatched", "app", 12, fx.EPOCH, run=fx.TICK_RUN, work=46962152715)
        self.gh.run_ledger(fx.comment(start, user=ACTIONS_BOT, at=fx.ago(hours=8)), fx.comment(sent, user=ACTIONS_BOT, at=fx.ago(hours=8)))
        self.gh.files[("app", 40)] = [{"filename": f"src/part{n}.py", "additions": n, "deletions": 1} for n in range(35)]
        self.gh.state_issue("Unstick", 88, [line("app#12", "again", fx.ago(hours=6)), line("app#12", "writer", fx.ago(hours=4), writer="gpt"),
                                            line("app#12", "narrow", fx.ago(hours=2), request="d" * 32)])
        planned = planner._Planner(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": tu.pol(tu.LADDER), "autostart": True}, lead={"policy": tu.pol(tu.LADDER)})
        planned.load_ledgers()
        files = planned.ladder_files("app", 40)
        self.assertEqual(files[0], "Files changed (35) in pull request #40:")
        self.assertEqual((len(files), files[-1]), (1 + planner.LADDER_FILES + 1, "- and 5 more"))
        self.assertIn("- src/part3.py (+3 -1)", files)
        (entry,) = [e for e in markers.run_entries([fx.comment(sent, user=ACTIONS_BOT)], ACTIONS_BOT)]
        self.assertEqual((entry["kind"], entry["work"]), ("dispatched", 46962152715))
        (began,) = markers.run_entries([fx.comment(start, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((began["family"], began["model"]), ("gpt", "gpt-6.2-sol"))
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            p = self.plan()
        (item,) = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        text = item["item"]["text"]
        self.assertIn("- fix by GPT (gpt-6.2-sol)", text)
        self.assertIn("/actions/runs/46962152715", text, "each start links its work run")

    def test_a_fresh_stop_on_a_pull_request_climbs_instead_of_resting(self):
        """One ticket's shape: a pull request at its start limit is not marked stuck; it climbs."""
        self.gh.add_pull("app", 12, 7)
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", fx.SHA)] = [fx.check("lint", conclusion="failure")]
        self.gh.run_ledger(*[fx.started("app", 7, mode="new" if n == 0 else "fix", at=fx.ago(minutes=50 - n)) for n in range(4)])
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [], "never a resting stuck label")
        (move,) = self.moves(p)
        self.assertEqual((move["move"], move["where"], move["pr"], move["issue"]), ("again", "pr", 12, 7))
        # The next tick, with its line written: the starts count from it, so it is started again.
        self.gh.state_issue("Unstick", 88, [line("app#7", "again", fx.ago(minutes=10), where="pr", pr=12)])
        p = self.plan()
        self.assertEqual((self.moves(p), [a["type"] for a in p["actions"] if a["type"] in ("work", "stuck")]), ([], ["work"]))

    def test_the_days_stuck_tickets_climb_even_behind_never_offered_ones(self):
        """Tick 46978212332 (2 Dec 2026, 21:47 UTC, the first after #860): 25 stuck tickets and no rung
        taken. The lead's read takes 8 stopped tickets a tick, never offered ones first, and the day's
        stuck pull requests had all been offered to VECTOR before the ladder began. The ladder now reads
        its own: the twelve of that day climb behind nine blocked tickets never offered."""
        with mock.patch.object(ladder, "LADDER_FROM", NOW - timedelta(hours=1)):
            for n in range(1, 10):
                self.gh.add_issue("app", 100 + n, labels=(self.cfg.label("ready"), self.cfg.label("blocked")))
                self.gh.comment_map[("app", 100 + n)] = [fx.comment(unstick.BLOCKED_WORDS + ", and why: it needs a person.", user=fx.BOT,
                                                                    at=fx.ago(hours=5))]
            lines = []
            for n, case in enumerate(CASES):
                number = 200 + n
                self.stopped(number, stop=case["stop"] + "\n\nNeeds a person: do it by hand.")
                # Offered to VECTOR before the ladder began (its earlier moves of that day).
                lines.append(line(f"app#{number}", "rule", fx.ago(hours=3), klass=unstick.classify(case["stop"]), request=f"{n + 1:032x}"))
            self.gh.state_issue("Unstick", 88, lines)
            moved = self.moves(self.plan())
        self.assertEqual(len(moved), 12, [m["card"] for m in moved])
        self.assertEqual({m["move"] for m in moved}, {"again"})
    def test_the_weeks_measure_counts_from_when_the_stuck_label_went_on(self):
        """2 Dec 2026: counting by a ticket's own updated time read 0 while 25 were stuck."""
        self.stopped(12)
        self.stopped(13)
        self.gh.items["app"][0]["updated_at"] = fx.ago(minutes=5)
        self.gh.events[("app", 12)] = [fx.labeled("agent-stuck", at=fx.ago(days=2))]
        self.gh.events[("app", 13)] = [fx.labeled("agent-stuck", at=fx.ago(hours=2))]
        self.assertEqual(self.plan(extra=tu.UNSTICK)["unstick"]["stuck_over_day"], 1)

    def test_off_with_the_switch_and_never_a_founders_matter(self):
        self.stopped()
        self.assertEqual(self.moves(self.plan(extra=tu.UNSTICK)), [], "ladder: false keeps the lead's own moves only")
        self.gh.items["app"].clear()
        self.stopped(13)
        self.gh.items["app"][-1]["title"] = "Choose the paid plan's prices"
        self.assertEqual(self.moves(self.plan()), [], "a founders' matter stays the owner's card")


class Dispatched(unittest.TestCase):
    def test_a_dispatched_run_is_written_down_by_its_id_and_the_start_names_its_model(self):
        import act
        from agentlib import markers
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        control.dispatched_run = 46962152715
        actor = act.Actor(fx.cfg(), write, control, "main")
        work = {"type": "work", "repo": "app", "issue": 7, "label_number": 7, "mode": "new", "pr": "", "attempt": 1, "reason": "", "runner": "lab",
                "review_runner": "lab", "account": 1, "tries": 1, "timeout_minutes": 90, "epoch": fx.EPOCH, "task_hash": "a" * 32, "ledger_mode": "new",
                "family": "gpt", "model": "gpt-6.2-sol", "plan": "chatgpt-plan", "why": "due"}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [work]})
        bodies = [e[3] for e in control.log if e[0] == "comment"]
        entries = markers.run_entries([fx.comment(b, user=ACTIONS_BOT) for b in bodies], ACTIONS_BOT)
        self.assertEqual([(e["kind"], e.get("model"), e.get("work")) for e in entries], [("start", "gpt-6.2-sol", 0), ("dispatched", "", 46962152715)])


class Acted(unittest.TestCase):
    def test_a_lab_hand_off_swaps_the_model_label(self):
        import act
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        actor = act.Actor(fx.cfg(), write, control, "main")
        fields = {"why": "Claude and GPT tried and stopped.", "done_when": "", "title": "", "writer": "lab"}
        actor.run({"actions": [{"type": "unstick", "repo": "app", "number": 7, "issue": 7, "card": "app#7", "klass": "starts", "move": "writer",
                                "reset": True, "where": "issue", "pr": 0, "request_id": "", "fields": fields, "writer": "lab",
                                "labels": ["agent-ready", "model:gpt"], "line": "Rung 2.", "why": "x"}]})
        self.assertIn(("remove_label", "app", 7, "model:gpt"), write.log)
        self.assertIn(("add_labels", "app", 7, ("model:lab",)), write.log)
        bodies = [e[3] for e in control.log if e[0] == "comment"]
        self.assertTrue(any('"writer": "lab"' in b and "request=-" in b for b in bodies), bodies)


if __name__ == "__main__":
    unittest.main()


class AHandOffIsAnotherGhost(unittest.TestCase):
    """Decided 2026-12-02: the ladder's hand-off to another model family puts
    another ghost on the ticket, with its own face and callsign; the old
    ghost's posts stay its own (docs/ghosts.md, "A hand-off")."""

    setUp, stopped, moves = Planned.setUp, Planned.stopped, Planned.moves

    def plan(self, requests=(), extra=tu.LADDER):
        policy = tu.pol(extra)
        import test_ghosts

        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghosts=test_ghosts.REGISTRY, ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def test_rung_two_names_a_new_ghost_and_the_ticket_wears_it_from_then_on(self):
        import test_ghosts

        self.stopped()
        self.gh.state_issue("Unstick", 88, [line("app#12", "again", fx.ago(hours=2))])
        (move,) = self.moves(self.plan())
        new, old = move["fields"].get("ghost"), move["fields"].get("from") or ""
        self.assertTrue(test_ghosts.REGISTRY.known(new), move["fields"])
        self.assertNotEqual(new, old)
        self.assertIn(f"Rung 2 of 4: {test_ghosts.REGISTRY.callsign(new)} (GPT) takes the branch", move["line"])
        text = unstick.comment(("app", 12), "starts", "writer", True, "issue", 0, "", fx.TICK_RUN, move["fields"], None)
        (written,) = unstick.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=30))], ACTIONS_BOT)
        self.assertEqual((written["ghost"], written["from_ghost"]), (new, old))
        # The next plan: the ticket's ghost is the new one, and its start line says so.
        self.gh.state_issue("Unstick", 88, [line("app#12", "again", fx.ago(hours=2)), fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=30))])
        p = self.plan()
        self.assertEqual(p["ghosts"]["app#12"]["id"], new)
        self.assertEqual(p["ghosts"]["app#12"]["assigned_by"], "handoff")
        handed = [l for l in p["unstick_lines"] if l["move"] == "writer"]
        self.assertEqual((handed[-1]["ghost"], handed[-1]["from_ghost"]), (new, old))
