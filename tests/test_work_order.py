"""One order for what grooming promotes and what a ghost starts
(agentlib/workorder.py). Each case changes one thing."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import config, ticketshape, workorder as wo  # noqa: E402

import fake_github as fx  # noqa: E402

TODAY = "2026-12-17"


def facts(ref, **over):
    return wo.Facts(**{"ref": ref, "created_at": "2026-12-10T00:00:00Z", "number": int(ref.split("-")[1]), **over})


def order(*rows, waits=None, today=TODAY):
    made = wo.Order(today, {f.ref: f for f in rows}, waits)
    return [f.ref for f in sorted(rows, key=made.key)]


class Places(unittest.TestCase):
    def test_the_groups_in_order(self):
        rows = [facts("A-1", filler=True), facts("A-2", priority="low"), facts("A-3"), facts("A-4", priority="medium"), facts("A-5", priority="high"),
                facts("A-6", priority="urgent"), facts("A-7", due="2026-12-20"), facts("A-8", first=True), facts("A-9", harm=True)]
        self.assertEqual(order(*rows), ["A-9", "A-8", "A-7", "A-6", "A-5", "A-4", "A-3", "A-2", "A-1"])

    def test_low_is_a_persons_later_and_stands_behind_what_nobody_marked(self):
        self.assertEqual(order(facts("A-1", priority="low"), facts("A-2")), ["A-2", "A-1"])

    def test_a_due_date_counts_from_its_latest_safe_start_by_size(self):
        self.assertEqual(wo.latest_start("2027-01-14", "M"), "2027-01-04", "the research's own example: 5 for the slow case, 5 spare")
        early, urgent = facts("A-1", due="2027-01-14"), facts("A-2", priority="urgent")
        self.assertEqual(order(early, urgent, today="2027-01-03"), ["A-2", "A-1"], "a day before, it ranks like any other")
        self.assertEqual(order(early, urgent, today="2027-01-04"), ["A-1", "A-2"])
        self.assertEqual(order(facts("A-1", due="2027-01-14", size="S"), urgent, today="2027-01-04"), ["A-2", "A-1"], "a small one can start later")
        self.assertEqual(order(facts("A-1", due="2026-12-20"), facts("A-2", due="2026-12-18")), ["A-2", "A-1"], "the earliest first")
        for due, first in (("2026-12-17", "A-1"), ("2026-12-15", "A-1"), ("2026-12-14", "A-2"), ("2026-12-06", "A-2")):
            self.assertEqual(order(facts("A-1", due=due), urgent)[0], first, f"{due}: it counts while ahead and for two days after")
        for bad in ("", None, "soon", "2026-13-40"):
            self.assertEqual(wo.latest_start(bad, "M"), "", bad)

    def test_a_blocker_takes_the_best_place_of_what_waits_on_it_however_many(self):
        rows = [facts("A-1"), facts("A-2", priority="high"), facts("A-3", priority="urgent"), facts("A-4"), facts("A-5")]
        self.assertEqual(order(*rows, waits={"A-3": ["A-1"], "A-2": [], "A-5": ["A-4"]}), ["A-1", "A-3", "A-2", "A-4", "A-5"],
                         "A-1 goes with the urgent A-3; A-4, which only an unmarked item waits on, gains nothing")
        chain = [facts("A-1"), facts("A-2"), facts("A-3", first=True), facts("A-4", priority="urgent")]
        self.assertEqual(order(*chain, waits={"A-3": ["A-2"], "A-2": ["A-1"]})[:3], ["A-1", "A-2", "A-3"], "through the one between")

    def test_a_loop_of_blockers_ends(self):
        rows = [facts("A-1"), facts("A-2", priority="high"), facts("A-3", priority="medium")]
        self.assertEqual(order(*rows, waits={"A-1": ["A-2"], "A-2": ["A-1"]}), ["A-1", "A-2", "A-3"])

    def test_a_proposal_nobody_accepted_gains_nothing_and_gives_nothing(self):
        rows = [facts("A-1", filler=True, priority="urgent"), facts("A-2", priority="low"), facts("A-3", priority="urgent")]
        self.assertEqual(order(*rows, waits={"A-3": ["A-1"]}), ["A-3", "A-2", "A-1"])
        self.assertEqual(order(*rows, waits={"A-1": ["A-2"]}), ["A-3", "A-2", "A-1"])
        self.assertEqual(order(facts("A-1", filler=True, first=True), facts("A-2", priority="urgent")), ["A-1", "A-2"], "but a person's own pick is theirs")

    def test_ties_the_owners_ask_then_the_cycle_then_the_oldest_then_the_number(self):
        rows = [facts("A-5"), facts("A-4"), facts("A-3", created_at="2026-12-01T00:00:00Z"), facts("A-2", cycle="next"), facts("A-1", cycle="current"),
                facts("A-9", asked=True)]
        self.assertEqual(order(*rows), ["A-9", "A-1", "A-2", "A-3", "A-4", "A-5"])
        self.assertEqual(order(facts("A-1", asked=True, cycle="current"), facts("A-2", priority="medium")), ["A-2", "A-1"], "a tie-break only")


class Read(unittest.TestCase):
    def test_a_critical_alert_is_the_event_buss_word_never_a_ghosts(self):
        said = "The lab alert KubeJobFailed fired (severity critical) in vault. Alertmanager sent it."
        self.assertTrue(wo.critical_alert("ghost/123/event/1", said))
        self.assertTrue(wo.critical_alert("ghost/123/event/1", "The alert Uptime of the site fired (severity critical) on x."))
        self.assertFalse(wo.critical_alert("ghost/123/task/1", said), "the same words in a ghost's own ticket")
        self.assertFalse(wo.critical_alert(None, said))
        self.assertFalse(wo.critical_alert("ghost/123/event/1", said.replace("critical", "warning")))

    def test_the_size(self):
        for text, size in {"Small: one file.": "S", "S, low risk.": "S", "Medium.": "M", "Large; it touches the store": "L", "": "M", "Low risk": "M"}.items():
            self.assertEqual(wo.size_of(text), size, text)

    def test_a_filing_never_says_this_first_of_itself(self):
        made, why, notes = ticketshape.check({"title": "Fix the parser", "why": "It drops a line.", "acceptance": "The test passes.", "kind": "fix", "repo": "app",
                                              "size": 10, "evidence": ["app#1"], "labels": ["This-First", "ui"]})
        self.assertEqual((why, made["labels"]), ("", ["ui"]))
        self.assertTrue(any("only a person says what goes first" in note for note in notes))

    def test_the_switch(self):
        self.assertEqual(config.parse(fx.BUSINESS).work_order, "ranked")
        self.assertEqual(config.parse(fx.BUSINESS + "work_order: before\n").work_order, "before")
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "work_order: newest\n")


class Why(unittest.TestCase):
    def test_one_plain_sentence_for_a_founder(self):
        rows = {f.ref: f for f in (facts("A-1"), facts("A-2", priority="urgent"), facts("A-3", due="2026-12-18"), facts("A-4", harm=True), facts("A-5", first=True),
                                   facts("A-6", filler=True), facts("A-7", priority="high", asked=True), facts("A-8"), facts("A-9", due="2026-12-16"),
                                   facts("A-10", cycle="current"), facts("A-11", priority="low"), facts("A-12"))}
        made = wo.Order(TODAY, rows, {"A-2": ["A-1"], "A-3": ["A-12"]})
        said = {"A-1": "another ticket waits on it, one marked urgent", "A-2": "it is marked urgent, and it has waited longest of those",
                "A-3": "it is due 18 December and has to start now to make it", "A-4": "an alarm says what it fixes is broken right now",
                "A-5": "it was asked for first", "A-6": "a writer was free and nothing accepted could use it", "A-7": "it is marked high, and the owner asked for it",
                "A-8": "it has waited longest of the tickets no one has marked", "A-9": "it was due 16 December", "A-10": "it is planned for this week",
                "A-11": "it is marked low, and it has waited longest of those",
                "A-12": "another ticket waits on it, one that is due 18 December and has to start now to make it"}
        for ref, words in said.items():
            self.assertEqual(made.why(rows[ref]), f"Next because {words}.", ref)
            self.assertNotRegex(made.why(rows[ref], 2), r"A-[0-9]|[a-z]+_[a-z]+", "no reference, no rule's name")
        self.assertTrue(made.why(rows["A-8"], 1).endswith(" 1 other ready ticket comes after it."))
        self.assertTrue(made.why(rows["A-8"], 3).endswith(" 3 other ready tickets come after it."))


if __name__ == "__main__":
    unittest.main()
