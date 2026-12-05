"""What a card outside Needs you waits for, in one plain line, and who moves
it next (sessions/waitwords.py; docs/sessions.md, "Command Center"). On
2 December 2026 the owner could not tell what 40 "Waiting on something"
cards waited for. No database."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import attention  # noqa: E402
import waitwords as W  # noqa: E402


class Words(unittest.TestCase):
    def test_live_work(self):
        self.assertEqual(W.live({"lane": "waiting", "waiting_on": "free_slot"}), ("Queued: starts when a ghost is free", "queue"))
        self.assertEqual(W.live({"lane": "waiting", "next_actor": "quota"}), ("Queued: starts when an account's usage resets", "queue"))
        self.assertEqual(W.live({"lane": "working", "next_actor": "reviewer"}), ("Waits for the reviewer", "reviewer"))
        self.assertEqual(W.live({"lane": "working", "next_actor": "ghost"}), ("A ghost is on it", "ghost"))
        self.assertEqual(W.live({"lane": "waiting", "phrase": "Parked · waits on: ticket ACME-63 done"}), ("Waits for ACME-63 to be done", "ticket"))
        self.assertEqual(W.live({"lane": "waiting", "phrase": "Split · waits on its 3 parts"}), ("Waits for its parts to land", "ticket"))

    def test_someone_elses_lane(self):
        self.assertEqual(W.other({"kind": "stuck", "for": "lead"}, {"triage_lane": "lead"}), ("VECTOR is sorting this out", "vector"))
        self.assertEqual(W.other({"kind": "stuck", "for": "coordinator"}, {"triage_lane": "coordinator"})[1], "builder")
        self.assertEqual(W.other({"kind": "tracker_item", "for": "lead"}), ("VECTOR decides whether it goes ahead", "vector"))
        self.assertEqual(W.other({"kind": "tracker_item", "for": "coordinator", "labels": ["lab"]}), ("A builder with lab access takes it", "builder"))
        self.assertEqual(W.other({"kind": "failed_run"})[1], "doctor")

    def test_parked_and_not_yet(self):
        self.assertEqual(W.parked("issue app#12 closed"), ("Waits for app#12 to land", "ticket"))
        self.assertEqual(W.parked("date 2026-12-09"), ("Waits until 2026-12-09", "ticket"))
        self.assertEqual(W.parked("owner-step sign the contract"), ("Waits for a founder's step", "ticket"))
        self.assertEqual(W.not_yet("Not yet: The new sign-in page ships first."), ("Waits for: the new sign-in page ships first.", "ticket"))
        self.assertEqual(W.GONE[1], "nobody")

    def test_every_mover_is_one_of_the_list_and_no_coordinator_words_for_the_lead(self):
        for _, mover in (W.live({}), W.other({"kind": "stuck"}, {"triage_lane": "lead"}), W.parked("x"), W.not_yet(""), W.GONE):
            self.assertIn(mover, W.MOVERS)
        snap = {"lane": "needs_you", "owner_level": False, "triage_lane": "lead", "ask": {"choices": [{"id": "retry", "label": "Try again"}]}}
        self.assertEqual(attention.fact_state(snap, {}), "VECTOR is sorting this out.")
        self.assertIn("VECTOR is sorting this out", attention.card_for_session(snap, None)["why_you"])


    def test_the_leads_lane_is_someone_elses_stop_never_the_owners(self):
        """The status feed's `lead` lane (decided 2026-12-03): a stop that is
        VECTOR's, told like a stop, never "Waiting for your decision"."""
        import questions
        import stats
        snap = {"lane": "lead", "owner_level": False, "triage_lane": "lead", "phrase": "Stuck · reviewed twice", "plain": "VECTOR is sorting this out.",
                "ask": {"choices": [{"id": "retry", "label": "Try again"}]}}
        self.assertTrue(attention.asks_a_person(snap), "the company's channel still hears of a stop")
        self.assertEqual(attention.fact_state(snap, {}), "VECTOR is sorting this out.")
        self.assertEqual(attention.fact_state({"lane": "lead"}, {}), "Waiting for the coordinator.", "not the owner's even without owner_level")
        self.assertEqual(attention.fact_state({"lane": "needs_you"}, {}), "Waiting for your decision.")
        self.assertIn("VECTOR is sorting this out", attention.card_for_session(snap, None)["why_you"])
        held = questions.held_of("lead", snap, "vector")
        self.assertEqual((held["class"], held["who"]), ("stuck", "vector"))
        self.assertEqual(stats.classify_wait(snap), "person")



class LaneWhy(unittest.TestCase):
    """A start chosen by a lane (`why=lane:<name>`) reads as the kind of work."""

    def test_a_lane_names_the_kind_of_work_and_an_unknown_code_is_no_reason(self):
        import waitwords
        self.assertEqual(waitwords.why_words("lane:ui"), "This kind of work (ui) goes to the writers that suit it")
        self.assertEqual(waitwords.why_words("weights"), waitwords.WHY_WORDS["weights"])
        self.assertIsNone(waitwords.why_words("lane:"))
        self.assertIsNone(waitwords.why_words("nonsense"))
        self.assertEqual(waitwords.writer_of({"writer": {"family": "gpt", "why": "lane:backend"}})["why"],
                         "This kind of work (backend) goes to the writers that suit it")

if __name__ == "__main__":
    unittest.main()
