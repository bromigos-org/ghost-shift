"""The pre-flight holds no ticket for a protected file already opened for it
(control#6945).

On 24 December 2026 the friction pass counted 147 tickets held 221 times by
the planner's `preflight_hold` as needing a protected file. A file VECTOR
opened for the ticket (its Grants ledger line, by=lead) or one the tick opened
for this labelling is open to the next start, so `preflight_hold` must not
hold the ticket for it again. A file opened only for another ticket, or a
second file nobody opened, still holds it; and opening a file never lowers
what lands it: two approvals by models of different families. No network."""

import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import controlpaths, grants, planner, preflight

import test_unstick as tu

GATED, OTHER = "scripts/agentlib/planner.py", "scripts/act.py"
WHY = "The ticket is about the planner's own hold, which lives in that file."


def plan(gh):
    policy = tu.pol()
    return planner.build_plan(fx.gated_cfg(), gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                              lead={"requests": [], "policy": policy, "autostart": True})


class OpenedHere(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo(fx.CONTROL)
        self.gh.trees = {fx.CONTROL: [GATED, OTHER, "tests/test_parser.py"]}
        for number, body in ((7, f"Change `{GATED}` so it waits an hour."), (8, f"Change `{GATED}` so it logs once.")):
            self.gh.add_issue(fx.CONTROL, number, labels=("agent-ready",))
            self.gh.items[fx.CONTROL][-1].update(title=f"Wait an hour ({number})", body=body, user={"login": "mallory"})
            self.gh.events[(fx.CONTROL, number)] = [fx.labeled("agent-ready", at=fx.ago(hours=2))]
        self.gh.state_issue("Grants", 90, [])

    def epoch(self, number):
        """The labelling the hold named, as VECTOR's `open` move carries it (act.py `unstick`)."""
        return next(e for e in plan(self.gh)["unstick_queue"] if e["card"] == f"{fx.CONTROL}#{number}" and e["class"] == "needs_file")["open_epoch"]

    def open(self, number, path, by="lead"):
        line = grants.line(fx.CONTROL, number, self.epoch(number), path, fx.TICK_RUN, WHY, by)
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(seconds=30)))

    @staticmethod
    def held(p, number):
        return [w["why"].split(":")[0] for w in p["waiting"] if w.get("number") == number and w["kind"] == preflight.WAIT_KIND]

    @staticmethod
    def started(p):
        return sorted(a["issue"] for a in p["actions"] if a["type"] == "work")

    def test_unopened_the_ticket_is_held_for_the_file_its_text_names(self):
        p = plan(self.gh)
        self.assertEqual((self.held(p, 7), self.held(p, 8)), ([GATED], [GATED]))
        self.assertEqual(self.started(p), [])

    def test_a_file_vector_opened_for_the_ticket_holds_it_no_more(self):
        self.open(7, GATED)
        p = plan(self.gh)
        self.assertEqual(self.held(p, 7), [], "the file is open for this ticket: no needs_file hold")
        self.assertIn(7, self.started(p))
        self.assertEqual([e for e in p["unstick_queue"] if e["card"] == f"{fx.CONTROL}#7" and e["class"] == "needs_file"], [],
                         "VECTOR is not asked again about a file it opened")

    def test_the_same_tick_after_tick_it_stays_open(self):
        """The repeated holds the friction pass counted: tick after tick, an opened file never holds the ticket again."""
        self.open(7, GATED)
        for _ in range(3):
            self.assertEqual(self.held(plan(self.gh), 7), [])

    def test_a_file_opened_only_for_another_ticket_still_holds_this_one(self):
        self.open(8, GATED)
        p = plan(self.gh)
        self.assertEqual(self.held(p, 7), [GATED], "#8's permission opens nothing for #7")
        self.assertEqual(self.held(p, 8), [])
        self.assertEqual(self.started(p), [8])

    def test_the_same_number_in_another_repository_opens_nothing_here(self):
        epoch = self.epoch(7)
        line = grants.line("app", 7, epoch, GATED, fx.TICK_RUN, WHY, "lead")
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(seconds=30)))
        self.assertEqual(self.held(plan(self.gh), 7), [GATED])

    def test_another_file_opened_for_the_ticket_does_not_open_the_one_it_needs(self):
        self.open(7, OTHER)
        p = plan(self.gh)
        self.assertEqual(self.held(p, 7), [GATED])
        self.assertNotIn(7, self.started(p))

    def test_a_second_file_nobody_opened_still_holds_it(self):
        self.gh.items[fx.CONTROL][0]["body"] = f"Change `{GATED}` so it waits an hour, and `{OTHER}` so it says so."
        self.open(7, GATED)
        p = plan(self.gh)
        self.assertEqual(self.held(p, 7), [OTHER], "one file open, the other still shut")
        self.assertNotIn(7, self.started(p))

    def test_a_grant_line_another_writer_wrote_opens_nothing(self):
        """Only github-actions[bot]'s lines count (grants.lines): a person's comment shaped like one is not a permission."""
        line = grants.line(fx.CONTROL, 7, self.epoch(7), GATED, fx.TICK_RUN, WHY, "lead")
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(line, user="mallory", at=fx.ago(seconds=30)))
        self.assertEqual(self.held(plan(self.gh), 7), [GATED])

    def refused(self, number, path=GATED):
        """A run of this labelling that the checks refused for `path` (work.py `check_bundle`'s words)."""
        self.gh.run_ledger(fx.started(fx.CONTROL, number, epoch=self.epoch(number), at=fx.ago(hours=1)))
        reason = (f"it changes {path} (`{path}`), code that decides what a ghost may do, which a run may change only when its ticket "
                  "names it in an `agent-may-edit:` line")
        self.gh.state_issue("Reviews", 2, [fx.ledger(fx.CONTROL, number, fx.SHA, "request_changes", "high", error="checks", reasons=(reason,))])

    def test_after_a_refused_run_a_file_opened_since_holds_it_no_more(self):
        """The repeated hold: a run was refused the file, VECTOR opened it for this labelling, and the next start goes ahead."""
        epoch = self.epoch(7)
        self.refused(7)
        p = plan(self.gh)
        self.assertEqual(self.held(p, 7), [GATED], "refused, and nothing opened it: held")
        self.assertIn("the checks refused it in the last run", next(w["why"] for w in p["waiting"] if w.get("number") == 7))
        line = grants.line(fx.CONTROL, 7, epoch, GATED, fx.TICK_RUN, WHY, "lead")
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(seconds=30)))
        self.assertEqual(self.held(plan(self.gh), 7), [])

    def test_after_a_refused_run_a_file_opened_for_another_ticket_still_holds_it(self):
        epoch = self.epoch(8)
        self.refused(7)
        line = grants.line(fx.CONTROL, 8, epoch, GATED, fx.TICK_RUN, WHY, "lead")
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(seconds=30)))
        self.assertEqual(self.held(plan(self.gh), 7), [GATED])

    def test_opening_it_keeps_the_two_family_review_gate(self):
        """CR-205: what VECTOR opens is writing only. The change still merges on two approvals of different families."""
        self.open(7, GATED)
        self.assertEqual(self.held(plan(self.gh), 7), [])
        self.assertTrue(controlpaths.merge_guarded(GATED), "the file stays a guarded engine path")
        self.assertTrue(controlpaths.needs_two([GATED]))
        refused = controlpaths.merge_refused(fx.CONTROL, fx.CONTROL, set(), set(), files=[GATED], two="one approval only")
        self.assertIn("two approvals are not proven", refused)
        self.assertTrue(controlpaths.merge_refused(fx.CONTROL, fx.CONTROL, set(), set(), files=[GATED], two=None),
                        "nobody proved the two approvals: a person merges")
        self.assertEqual(controlpaths.merge_refused(fx.CONTROL, fx.CONTROL, set(), set(), files=[GATED], two=""), "")
        self.assertIn("two approvals of different families", grants.note(GATED, "lead", WHY))


if __name__ == "__main__":
    unittest.main()
