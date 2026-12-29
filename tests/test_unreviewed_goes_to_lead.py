"""A pull request no reviewer could judge goes to the lead, never a person
(the owner's standing rule; planner `review_or_wait` and `unreviewed_words`,
unstick class `unreviewed`, feed `decider`).

After a second non-answer on one commit the commits are pushed for the pull
request's checks (work.py, this change). If its review then also fails
`review_tries` times, or its review runs die before a verdict, the stop is
the lead's card: VECTOR re-scopes it, hands it to the other writer or closes
it. No path makes a founder question or a "Needs you" card.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

import fake_github as fx
from fake_github import ACTIONS_BOT, FakeGitHub, SHA
from test_planner import NOW, actions, plan
import test_unstick

from agentlib import feed, friction, planner, unstick

# The kinds of action that ask a person or a founder anything.
PERSON_ACTIONS = ("question", "founder_question", "owner_ask", "ask_owner", "needs_you")


class TheStopIsTheLeads(unittest.TestCase):
    def words(self, policy=True):
        me = SimpleNamespace(unstick_policy=object() if policy else None)
        return planner._Planner.unreviewed_words(me, SHA, "the agent reviewer failed to give a verdict 3 times")

    def test_its_words_are_the_unreviewed_class_and_never_ask_a_person(self):
        text = self.words()
        self.assertTrue(text.startswith(unstick.UNREVIEWED_WORDS))
        self.assertEqual(unstick.classify(text), "unreviewed")
        self.assertIn("VECTOR moves it on", text)
        self.assertNotIn("Needs a person", text)
        self.assertNotIn("by hand", text)

    def test_the_planners_short_reasons_classify_too(self):
        self.assertEqual(unstick.classify("the reviewer was unavailable 3 times"), "unreviewed")
        self.assertEqual(unstick.classify(f"3 review runs for {SHA[:12]} ended without recording a verdict"), "unreviewed")

    def test_the_lead_has_moves_for_it(self):
        self.assertIn("unreviewed", unstick.CLASSES)
        self.assertEqual(set(unstick.allowed(0, True, "unreviewed")), {"rule", "narrow", "writer", "drop"})
        self.assertIn("unreviewed", friction.STOP_WORDS)

    def test_the_feed_reads_its_reason(self):
        why, _at = feed.explain([{"user": {"login": "bot"}, "body": self.words(), "created_at": "2026-12-09T15:00:00Z"}], "bot")
        self.assertIn("No reviewer could give a verdict on", why)


class EveryPathEndsWithTheLead(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]

    def assert_leads(self, p):
        types = [a["type"] for a in p["actions"]]
        self.assertFalse(set(types) & set(PERSON_ACTIONS), types)
        (stuck,) = actions(p, "stuck")
        self.assertEqual(unstick.classify(stuck["comment"]), "unreviewed")
        self.assertEqual(unstick.classify(stuck["why"]), "unreviewed")
        self.assertNotIn("Needs a person", stuck["comment"])
        return stuck

    def test_a_reviewer_unavailable_review_tries_times(self):
        # Each line from a review run of this commit (planner `verdicts` takes no other).
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "unavailable", "unknown", engine="gate", error="engine", at=fx.ago(minutes=60 - n),
                                                     run=fx.register(900 + n, "review.yml", f"review app#12 {SHA}")) for n in range(3)])
        self.assert_leads(plan(self.gh, cfg=fx.cfg(review_tries=3, review_retry_minutes=15)))

    def test_review_runs_that_die_before_a_verdict(self):
        self.gh.run_ledger(*[fx.review_started("app", 12, SHA, at=fx.ago(minutes=m)) for m in (50, 40, 30)])
        self.assert_leads(plan(self.gh))

    def test_after_vectors_ruling_its_review_starts_again(self):
        """2026-12-24, control#5814: ruled "review it again" three times, and stopped within minutes each time on the same three old tries."""
        def tries(*minutes, first=900):
            return [fx.ledger("app", 7, SHA, "unavailable", "unknown", engine="gate", error="engine", at=fx.ago(minutes=m),
                              run=fx.register(first + n, "review.yml", f"review app#12 {SHA}")) for n, m in enumerate(minutes)]
        def ruled(minutes, klass="unreviewed"):
            text = unstick.comment(("app", 7), klass, "rule", False, "pr", 12, "a" * 32, fx.TICK_RUN, {"why": "Read it again.", "done_when": "", "title": ""}, None)
            return fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=minutes), id=1)
        for died in (False, True):
            for after, klass, again in (((), "unreviewed", True), ((40, 30), "unreviewed", True), ((40, 35, 30), "unreviewed", False), ((), "review_cap", False)):
                with self.subTest(died=died, after=after, klass=klass):
                    self.setUp()
                    ages = (300, 200, 100, *after)
                    if died:
                        self.gh.run_ledger(*[fx.review_started("app", 12, SHA, at=fx.ago(minutes=m)) for m in ages])
                    else:
                        self.gh.state_issue("Reviews", 2, tries(*ages))
                    self.gh.state_issue("Unstick", 88, [ruled(60, klass)])
                    policy = test_unstick.pol()
                    p = planner.build_plan(fx.cfg(review_tries=3, review_retry_minutes=15), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                           lead={"requests": [], "policy": policy, "autostart": True})
                    if again:
                        self.assertEqual(([a["pr"] for a in actions(p, "review")], actions(p, "stuck")), ([12], []))
                    else:
                        self.assertEqual(actions(p, "review"), [])
                        self.assert_leads(p)

    def test_the_card_is_vectors_never_needs_you(self):
        # The feed's decider, with and without triage: the lead's lane, not the owner's.
        for triage in (None, object()):
            with self.subTest(triage=triage is not None):
                me = SimpleNamespace(plan={"unstick": {}}, triage=triage)
                entry = {"repo": "app", "issue": 7, "kind": "stuck", "lane": "needs_you", "why": "the reviewer was unavailable 3 times",
                         "ask": {"choices": ["handoff", "retry"]}}
                feed.Feed.decider(me, entry) if hasattr(feed, "Feed") else feed_decider(me, entry)
                self.assertEqual(entry["lane"], feed.LEAD_LANE)
                self.assertFalse(entry["owner_level"])
                self.assertNotIn("handoff", entry["ask"]["choices"])
                self.assertIn("VECTOR is sorting this out", entry["plain"])


def feed_decider(me, entry):
    owner = next(cls for cls in vars(feed).values() if isinstance(cls, type) and "decider" in vars(cls))
    return owner.decider(me, entry)


if __name__ == "__main__":
    unittest.main()
