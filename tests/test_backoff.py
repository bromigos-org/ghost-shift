"""Stop re-starting the same failing ticket (agentlib/backoff.py; the
yield audit of 2026-12-14): the start caps count one labelling, so a
relabelled ticket started over and over (control#2371: 11 starts over 5
labellings in two days). Past `backoff.limit` starts over every labelling
of a week it is held for the lead to re-groom, never started again as is."""

import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import backoff, markers, planner, preflight

ACTIONS_BOT = "github-actions[bot]"
OLD = ["20261124T100000Z", "20261125T100000Z", "20261126T100000Z"]   # earlier labellings, within the week
STALE = "20261117T100000Z"                                          # more than a week before NOW
# A tick run alive through every labelling here (a ledger line counts only inside its run's lifetime).
OLD_TICK = fx.register(1_914_002, "tick.yml", "tick", event="schedule", created="2026-11-15T00:00:00Z")


def plan(gh, cfg=None):
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, 2)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def waits(p, number):
    return [w for w in p["waiting"] if w.get("number") == number]


class Counts(unittest.TestCase):
    def test_the_line_is_one_and_a_half_labellings(self):
        self.assertEqual(backoff.limit(4), 6)
        self.assertEqual(backoff.limit(2), 4, "at least two more than one labelling")

    def test_starts_over_every_labelling_of_the_week_count(self):
        lines = [{"repo": "app", "issue": 7, "kind": "start", "epoch": e, "at": markers.parse_epoch(e)} for e in OLD + [STALE]]
        lines.append({"repo": "app", "issue": 8, "kind": "start", "epoch": OLD[0], "at": markers.parse_epoch(OLD[0])})
        taken = {OLD[0]: [], OLD[1]: [{"at": markers.parse_epoch(OLD[1])}] * 2, OLD[2]: [{"at": markers.parse_epoch(OLD[2])}]}
        used, labellings = backoff.spent(lines, "app", 7, NOW, lambda ep: taken.get(ep, [{"at": markers.parse_epoch(ep)}]))
        self.assertEqual((used, labellings), (3, 3), "a labelling's refunded starts are taken back; a stale labelling is not counted")


class Planned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.gh.items["app"][-1].update(title="Fix the parser", body="Fix the empty-line case in src/parser.py.")

    def starts(self, epochs, per=2):
        lines = []
        for epoch in epochs:
            for _ in range(per):
                lines.append(fx.comment(markers.run_marker("start", "app", 7, epoch, "new", 1, run=OLD_TICK),
                                        user=ACTIONS_BOT, at=markers.iso(markers.parse_epoch(epoch))))
        self.gh.run_ledger(*lines)

    def test_a_ticket_under_the_line_starts(self):
        self.starts(OLD[:2])          # 4 starts over two earlier labellings
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_a_ticket_past_the_line_waits_for_the_lead_and_is_said_once(self):
        self.starts(OLD)              # 6 starts over three earlier labellings
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [], "no writer is spent on it again")
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], preflight.CANNOT_KIND)
        self.assertIn("6 starts over 3 labellings", wait["why"])
        (note,) = actions(p, "note")
        self.assertIn("Not started again", note["comment"])
        self.assertIn(preflight.OVERRIDE, note["comment"])
        self.gh.comment_map[("app", 7)] = [fx.comment(note["comment"], user=fx.BOT)]
        self.assertEqual(actions(plan(self.gh), "note"), [], "said once a labelling")

    def test_a_week_old_labelling_no_longer_counts(self):
        self.starts([STALE, STALE.replace("17T", "18T"), OLD[0]])
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_a_person_lets_it_start_with_one_line(self):
        self.starts(OLD)
        self.gh.comment_map[("app", 7)] = [fx.comment(preflight.OVERRIDE, user=fx.OWNER, at=fx.ago(minutes=1))]
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])


if __name__ == "__main__":
    unittest.main()
