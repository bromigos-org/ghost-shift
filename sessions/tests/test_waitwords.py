"""What a card outside Needs you waits for, in one plain line, and who moves
it next (sessions/waitwords.py; docs/sessions.md, "Command Center"). On
2 December 2026 the owner could not tell what 40 "Waiting on something"
cards waited for. No database."""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import attention  # noqa: E402
import waitwords as W  # noqa: E402


class Words(unittest.TestCase):
    def test_live_work(self):
        self.assertEqual(W.live({"lane": "waiting", "waiting_on": "free_slot"}), ("Queued: starts when a ghost is free", "queue"))
        self.assertEqual(W.live({"lane": "waiting", "next_actor": "quota"}), ("Queued: starts when an account's usage resets", "queue"))
        # The card's own line names when it resumes.
        self.assertEqual(W.live({"lane": "waiting", "next_actor": "quota", "waiting_on": "account_reset",
                                 "plain": "Waiting for the limit to reset, resumes at 3:40 PM."}),
                         ("Waiting for the limit to reset, resumes at 3:40 PM", "queue"))
        self.assertEqual(W.live({"lane": "working", "next_actor": "reviewer"}), ("Waits for the reviewer", "reviewer"))
        # Whose plan is used up and until when, as the card's own line says it (agentlib/spentplans.py `plain`).
        self.assertEqual(W.live({"lane": "waiting", "waiting_on": "reviewer", "plain": "Waiting for a second company's review, until Dec 31, 4:00 PM: "
                                 "the Copilot plan is used up."}),
                         ("Waiting for a second company's review, until Dec 31, 4:00 PM: the Copilot plan is used up", "reviewer"))
        self.assertEqual(W.live({"lane": "waiting", "waiting_on": "reviewer", "plain": "Waiting for the reviewer, who couldn't be reached."})[0],
                         "Waits for the reviewer")
        self.assertEqual(W.live({"lane": "working", "next_actor": "ghost"}), ("A ghost is on it", "ghost"))
        self.assertEqual(W.live({"lane": "waiting", "phrase": "Parked · waits on: ticket ACME-63 done"}), ("Waits for ACME-63 to be done", "ticket"))
        self.assertEqual(W.live({"lane": "waiting", "phrase": "Split · waits on its 3 parts"}), ("Waits for its parts to land", "ticket"))

    def test_someone_elses_lane(self):
        self.assertEqual(W.other({"kind": "stuck", "for": "lead"}, {"triage_lane": "lead"}), ("VECTOR is sorting this out", "vector"))
        # A stop nobody reads now says until when, as the tick wrote it (2026-12-26: 14 tickets read "is sorting this out" for days).
        held = {"triage_lane": "lead", "lane": "lead", "owner_level": False, "ask": {"choices": [{"id": "retry"}]},
                "plain": "Held back until Dec 28, 9:19 PM after four restarts, then VECTOR decides."}
        self.assertEqual(W.other({"kind": "stuck", "for": "lead"}, held, "Lead · Sam"), ("Held back until Dec 28, 9:19 PM after four restarts, then Lead · Sam decides", "vector"))
        self.assertEqual(attention.fact_state(held, {}), "Held back until Dec 28, 9:19 PM.")
        self.assertEqual(attention.card_for_session(held, None)["why_you"], "Held back until Dec 28, 9:19 PM after four restarts, then VECTOR decides; you see it for information.")
        asks = {**held, "plain": "It waits for the answer to the question its ghost asked. The ghost stopped."}
        self.assertEqual(attention.fact_state(asks, {}), "It waits for the answer to the question its ghost asked.")
        owners = {**held, "plain": "It waits for the owner: only they answer Q-514. The ghost stopped."}
        self.assertEqual(W.other({"kind": "blocked", "for": "lead"}, owners, "Lead · Sam"), ("It waits for the owner: only they answer Q-514", "founder"))
        self.assertEqual(attention.fact_state(owners, {}), "It waits for the owner.")
        self.assertEqual(W.other({"kind": "stuck", "for": "coordinator"}, {"triage_lane": "coordinator"})[1], "builder")
        self.assertEqual(W.other({"kind": "tracker_item", "for": "lead"}), ("VECTOR decides whether it goes ahead", "vector"))
        self.assertEqual(W.other({"kind": "tracker_item", "for": "coordinator", "labels": ["lab"]}), ("A builder with lab access takes it", "builder"))
        self.assertEqual(W.other({"kind": "failed_run"})[1], "doctor")

    def test_the_lead_by_its_tenants_own_name(self):
        """P1-7 (orchestrator design 2026-12-12): Bromigos's business names its lead ("Lead · Sam"
        in ghosts.yml `names.vector`); every other tenant reads exactly as before."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            business, ghosts_file = os.path.join(tmp, "b.yml"), os.path.join(tmp, "g.yml")
            with open(business, "w", encoding="utf-8") as f:
                f.write("business: Bromigos   # the broker's name\n")
            with open(ghosts_file, "w", encoding="utf-8") as f:
                f.write("lead: vector\nnames:\n  # the lead's character\n  vector: Sam\n  builder: Maxine\nexclude: []\n")
            named = W.lead_names((business, ghosts_file))
            self.assertEqual(named, {"bromigos": "Sam"})
            with mock.patch.object(W, "_LEAD_NAMES", named):
                self.assertEqual(W.lead_callsign("bromigos"), "Lead · Sam")
                self.assertEqual((W.lead_callsign("northwind"), W.lead_words("northwind")), (None, "VECTOR"))
                lead = W.lead_words("bromigos")
                self.assertEqual(W.other({"kind": "stuck", "for": "lead"}, {"triage_lane": "lead"}, lead), ("Lead · Sam is sorting this out", "vector"))
                self.assertEqual(W.other({"kind": "tracker_item", "for": "lead"}, None, lead), ("Lead · Sam decides whether it goes ahead", "vector"))
                # NORTHWIND's shape: its own agent, untouched.
                northwind = W.lead_words("northwind")
                self.assertEqual(W.other({"kind": "stuck", "for": "lead"}, {"triage_lane": "lead"}, northwind), ("VECTOR is sorting this out", "vector"))
                card = attention.decided_card("Which?", [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}], "a", "smaller", lead)
                self.assertEqual((card["why_you"], card["decided"]["line"]), ("Lead · Sam decided this one; you can overrule it.", "Lead · Sam decided: A, because smaller"))
                self.assertEqual(attention.decided_card("Which?", [{"id": "a", "label": "A"}], "a", None, northwind)["why_you"],
                                 "VECTOR decided this one; you can overrule it.")
                stored = {"goal": "Fix it", "state": "VECTOR is sorting this out.", "stage": 2, "by": "facts"}
                self.assertEqual(attention.public(stored, lead)["state"], "Lead · Sam is sorting this out.")
                self.assertEqual(attention.public(stored, northwind)["state"], "VECTOR is sorting this out.")
        # No files beside the store (a test run, another business's image): nobody renamed.
        self.assertEqual(W.lead_names((os.path.join(HERE, "none.yml"), os.path.join(HERE, "none2.yml"))), {})
        self.assertEqual(W.parse_lead_name("business: northwind\n", "# names:\n#   vector: Sam\n"), ("northwind", None))
        self.assertEqual(W.parse_lead_name("business: Bromigos\n", "names: {builder: Max, vector: Sam}\n"), ("bromigos", "Sam"))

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
