"""A ticket that only needs starting again starts again by itself (ticket 486,
control#2302): a stuck ticket whose start label a person in allowed_actors put
on again after the bot's stuck label is started fresh, with no one also taking
the stuck label off.

2026-12-01: two tickets the coordinator edited on purpose while a run was
going stopped with "the issue was edited after it was handed to agents;
re-apply `agent-ready`", were labelled again, and still sat stuck until a
person also took `agent-stuck` off."""

import unittest

import fake_github as fx
from fake_actor import ActorFixture
from fake_github import BOT, OWNER

from agentlib import markers, planner

READY, STUCK = "agent-ready", "agent-stuck"
STUCK_AT = fx.ago(hours=3)
RELABELLED_AT = fx.ago(hours=1)


def unlabeled(label, actor=OWNER, at=None):
    return {"event": "unlabeled", "label": {"name": label}, "actor": {"login": actor}, "created_at": at or fx.ago(hours=1)}


class StuckGitHub(fx.FakeGitHub):
    def __init__(self, relabel_by=OWNER, relabel_at=RELABELLED_AT, stuck_by=BOT):
        super().__init__()
        self.add_repo("app")
        self.add_issue("app", 7, labels=(READY, STUCK), labeled_at=fx.ago(hours=6))
        events = [fx.labeled(READY, OWNER, fx.ago(hours=6)), fx.labeled(STUCK, stuck_by, STUCK_AT)]
        if relabel_by:
            # Taken off and put on again: the only way to label it again while it is on.
            events += [unlabeled(READY, relabel_by, fx.ago(hours=1, minutes=1)), fx.labeled(READY, relabel_by, relabel_at)]
        self.events["app", 7] = events
        self.comment_map["app", 7] = [fx.comment("Agent run (new work) for #7: ... result: no pull request (the issue was edited after it was "
                                                 "handed to agents; re-apply `agent-ready` to start over with the new text).", at=STUCK_AT)]


class Planned(unittest.TestCase):
    def plan(self, gh):
        return planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [])

    def restarts(self, plan):
        return [a for a in plan["actions"] if a["type"] == "relabelled"]

    def test_a_persons_labelling_after_the_bots_stuck_label_starts_it_fresh(self):
        plan = self.plan(StuckGitHub())
        (action,) = self.restarts(plan)
        self.assertEqual((action["repo"], action["number"], action["actor"]), ("app", 7, OWNER))
        self.assertEqual((action["stuck_at"], action["labeled_at"]), (STUCK_AT, RELABELLED_AT))
        self.assertIn("put `agent-ready` on again after this stopped", action["comment"])
        self.assertIn("fresh count of starts", action["comment"])
        # Nothing else is started on it this tick, and it never shows as a person's stop.
        self.assertFalse([a for a in plan["actions"] if a["type"] == "work" and a.get("issue") == 7])
        (wait,) = [w for w in plan["waiting"] if (w["repo"], w["number"]) == ("app", 7)]
        self.assertEqual(wait["kind"], "queued")
        self.assertNotIn(("app", 7), [(e["repo"], e["number"]) for e in plan.get("needs_person") or [] if isinstance(e, dict) and "number" in e])

    def test_left_stuck_when_no_one_labelled_it_again(self):
        plan = self.plan(StuckGitHub(relabel_by=None))
        self.assertEqual(self.restarts(plan), [])
        (wait,) = [w for w in plan["waiting"] if (w["repo"], w["number"]) == ("app", 7)]
        self.assertEqual(wait["kind"], "stuck")

    def test_left_stuck_when_the_labelling_is_not_a_persons_in_allowed_actors(self):
        for who in (BOT, "mallory"):
            with self.subTest(who):
                self.assertEqual(self.restarts(self.plan(StuckGitHub(relabel_by=who))), [])

    def test_left_stuck_when_a_person_put_the_stuck_label_on(self):
        # A person's own stuck label is their stop: a labelling does not lift it.
        self.assertEqual(self.restarts(self.plan(StuckGitHub(stuck_by=OWNER))), [])

    def test_left_stuck_when_the_stuck_label_is_newer_than_the_labelling(self):
        gh = StuckGitHub()
        gh.events["app", 7].append(fx.labeled(STUCK, BOT, fx.ago(minutes=30)))
        self.assertEqual(self.restarts(self.plan(gh)), [])


class Act(ActorFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.write.add_repo("app")
        self.write.add_issue("app", 7, labels=(READY, STUCK))
        self.write.events["app", 7] = [fx.labeled(READY, OWNER, fx.ago(hours=6)), fx.labeled(STUCK, BOT, STUCK_AT),
                                        unlabeled(READY, OWNER, fx.ago(hours=1, minutes=1)), fx.labeled(READY, OWNER, RELABELLED_AT)]

    def action(self, **over):
        return {"type": "relabelled", "repo": "app", "number": 7, "stuck_at": STUCK_AT, "labeled_at": RELABELLED_AT, "actor": OWNER,
                "comment": "Started fresh: alice put `agent-ready` on again after this stopped.", "why": "alice put it on again", **over}

    def test_the_stuck_label_comes_off_with_one_comment_saying_why(self):
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.actor.failed, 0)
        self.assertEqual([e[0] for e in self.write.log], ["comment", "remove_label"])
        self.assertTrue(self.write.log[0][3].startswith("Started fresh: alice"))
        self.assertTrue(self.write.log[0][3].endswith(f"<!-- agent-relabelled {RELABELLED_AT} -->"))
        self.assertEqual(self.write.log[1], ("remove_label", "app", 7, STUCK))
        self.assertEqual(self.actor.results[-1][0], "started fresh")

    def test_a_retry_does_not_comment_again(self):
        self.write.comment_map["app", 7] = [fx.comment(f"Started fresh.\n\n<!-- agent-relabelled {RELABELLED_AT} -->", user=BOT)]
        self.actor.run({"actions": [self.action()]})
        self.assertEqual([e[0] for e in self.write.log], ["remove_label"])

    def test_a_ticket_that_changed_since_the_plan_is_left(self):
        cases = {
            "stuck again since": lambda gh: gh.events["app", 7].append(fx.labeled(STUCK, BOT, fx.ago(minutes=5))),
            "already unstuck": lambda gh: gh.items["app"][0].update(labels=[{"name": READY}]),
            "start label off": lambda gh: gh.items["app"][0].update(labels=[{"name": STUCK}]),
            "working": lambda gh: gh.items["app"][0]["labels"].append({"name": "agent-working"}),
            "closed": lambda gh: gh.items["app"][0].update(state="closed"),
        }
        for words, change in cases.items():
            with self.subTest(words):
                self.setUp()
                change(self.write)
                self.actor.run({"actions": [self.action()]})
                self.assertEqual(self.write.log, [])
                self.assertEqual((self.actor.failed, self.actor.results[-1][0]), (0, "left stuck"))


class NextTick(unittest.TestCase):
    def test_after_the_bot_took_the_stuck_label_off_it_starts_from_the_persons_labelling(self):
        events = [fx.labeled(READY, OWNER, fx.ago(hours=6)), fx.labeled(STUCK, BOT, STUCK_AT), unlabeled(READY, OWNER, fx.ago(hours=1, minutes=1)),
                  fx.labeled(READY, OWNER, RELABELLED_AT), unlabeled(STUCK, BOT, fx.ago(minutes=50))]
        found = planner.start_epoch(events, READY, lambda actor: actor == OWNER, [OWNER], (STUCK, "agent-blocked"))
        self.assertEqual(found, (OWNER, markers.parse_time(RELABELLED_AT)))


if __name__ == "__main__":
    unittest.main()
