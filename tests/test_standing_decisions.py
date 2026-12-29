"""The standing decisions register (standing-decisions.yml; agentlib/standing.py;
docs/lead.md, "Standing decisions"): the file holds its shape, every entry
is whole, what it settles is said by code, and the tick hands it to the lead.

The owner, 2026-12-15: of 49 questions in Needs you, about 25 were settled by
his standing decisions or repeated one he had open, and the system could not
answer them; the system answers these itself next time. This business's own
entries are tests/test_this_business.py's."""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import miniyaml, standing  # noqa: E402


def register() -> dict:
    with open(os.path.join(ROOT, standing.FILE), encoding="utf-8") as handle:
        return miniyaml.loads(handle.read())


def entry(**changes) -> dict:
    base = {"rule": "Payments are taken only on the website, through Stripe.", "date": "2026-11-06", "source": "the owner, 6 Nov 2026",
            "settles": ["ACME-7"], "match": ["in-app purchase"], "answer": "decline", "label": "No: website only", "effect": "Dropped: payments stay on the website."}
    base.update(changes)
    return base


class TheFile(unittest.TestCase):
    def test_this_checkouts_register_if_any_is_whole(self):
        """What every business's register holds (its values are tests/test_this_business.py's)."""
        if not os.path.exists(os.path.join(ROOT, standing.FILE)):
            self.skipTest("this business keeps no register")
        entries, errors = standing.check(register())
        self.assertEqual(errors, [])
        self.assertEqual(len(entries), len(register()["decisions"]), "none left out")


class TheShape(unittest.TestCase):
    def test_each_field_is_checked(self):
        for changes, words in (({"answer": "maybe"}, "answer is one of"), ({"date": "15 Dec"}, "date is"),
                               ({"settles": ["bromi 7"]}, "settles is"), ({"match": ["IN-APP " * 20]}, "match is"),
                               ({"label": "x" * 61}, "label"), ({"extra": 1}, "needs"), ({"rule": ""}, "rule")):
            with self.subTest(changes=changes):
                entries, errors = standing.check({"schema": 1, "decisions": {"SD-1": entry(**changes)}})
                self.assertEqual(entries, [], "left out, never half used")
                self.assertTrue(errors and words in errors[0], errors)
        self.assertEqual(standing.check({"decisions": {}})[1], ["the register needs `schema: 1` and a `decisions:` mapping"])
        self.assertIn("an id is SD-<n>", standing.check({"schema": 1, "decisions": {"D1": entry()}})[1][0])

    def test_one_question_is_settled_by_one_entry(self):
        entries, errors = standing.check({"schema": 1, "decisions": {"SD-1": entry(), "SD-2": entry(answer="go")}})
        self.assertEqual([e["id"] for e in entries], ["SD-1"])
        self.assertIn("ACME-7 already settled by SD-1", errors[0])

    def test_matching_is_by_code(self):
        entries, _ = standing.check({"schema": 1, "decisions": {
            "SD-1": entry(settles=[], match=["app store + subscription", "licen + pool"]),
            "SD-2": entry(settles=["ACME-9"], match=[], date="2026-12-15", answer="go", label="Build it", effect="A ghost builds it.")}})
        self.assertEqual([e["id"] for e in entries], ["SD-2", "SD-1"], "newest first")
        self.assertEqual(standing.settles(entries, ("ACME-9",), ("app store subscription",))["id"], "SD-2", "a named item first")
        self.assertEqual(standing.settles(entries, (), ("Sell the subscription in the App Store",))["id"], "SD-1", "every part, any order")
        self.assertEqual(standing.settles(entries, (), ("Check the licences of the pool",))["id"], "SD-1", "a part is a word's start")
        self.assertIsNone(standing.settles(entries, (), ("The App Store listing",)), "one part missing")
        self.assertIsNone(standing.settles(entries, (), ("unlicensed pool",)), "never inside a word")

    def test_two_rules_that_disagree_settle_nothing(self):
        entries, _ = standing.check({"schema": 1, "decisions": {
            "SD-1": entry(settles=[], match=["gpu"]), "SD-2": entry(settles=[], match=["pool"], answer="go", label="Build it", effect="A ghost builds it.")}})
        self.assertIsNone(standing.settles(entries, (), ("the GPU pool",)), "never a guess")
        self.assertEqual(standing.settles(entries, (), ("the GPU",))["id"], "SD-1")

    def test_confirm_is_true_or_left_out(self):
        entries, errors = standing.check({"schema": 1, "decisions": {"SD-1": entry(confirm=True)}})
        self.assertEqual((entries[0]["confirm"], errors), (True, []))
        self.assertEqual(standing.entries_of(entries), entries, "the feed carries it")
        self.assertEqual(standing.check({"schema": 1, "decisions": {"SD-1": entry(confirm=False)}})[0], [])
        self.assertNotIn("confirm", standing.check({"schema": 1, "decisions": {"SD-1": entry()}})[0][0])

    def test_the_day_an_item_says_it_was_decided_on(self):
        for title, text, day in (("Sell backup, after labs are on sale (decided 18 Dec)", "", "2026-12-18"),
                                 ("Sell backup", "Decided. The owner, 18 December 2026, 17:25 PT, answering the lead.", "2026-12-18"),
                                 ("Sell backup", "**Decided** on 2026-12-18.", "2026-12-18"),
                                 ("Price list (decided 3 Dec)", "Decided. The owner, 18 December 2026.", "2026-12-18"),
                                 ("Launch (decided 30 Dec)", "", "2025-12-30"),
                                 ("Launch", "Decided. The owner, 30 December 2026.", ""),
                                 ("Decide the launch by 18 Dec", "We decided nothing yet.", ""),
                                 ("Launch", "Some words.\nDecided. The owner, 18 December 2026.", ""),
                                 ("Launch (decided 99 Dec)", None, "")):
            self.assertEqual(standing.decided_on(title, text, "2026-12-26"), day, (title, text))

    def test_the_feed_carries_it_and_the_lead_checks_it_again(self):
        entries, _ = standing.check({"schema": 1, "decisions": {"SD-1": entry(), "SD-2": entry(settles=["Q-9"], match=[], date="2026-12-15")}})
        self.assertEqual(len(entries), 2)
        carried = standing.entries_of(entries)
        self.assertEqual(carried, entries, "what the feed carries is read back whole")
        self.assertEqual(standing.entries_of([{"id": "SD-1", "rule": "x"}, "nope"]), [], "a broken entry is left out")
        self.assertEqual(standing.entries_of(None), [])

    def test_the_tick_hands_it_to_the_lead(self):
        from agentlib import config, feed
        built = feed._Feed.__new__(feed._Feed)
        built.warnings = []
        with tempfile.TemporaryDirectory() as root, mock.patch.object(config, "repo_root", lambda: root):
            self.assertIsNone(built.standing(), "a business with no register")
            with open(os.path.join(root, standing.FILE), "w", encoding="utf-8") as handle:
                handle.write('schema: 1\ndecisions:\n  SD-1:\n    rule: "Payments are taken only on the website."\n    date: "2026-11-06"\n'
                             '    source: "the owner, 6 Nov"\n    settles: [ACME-7]\n    answer: decline\n    label: "No: website only"\n'
                             '    effect: "Dropped: payments stay on the website."\n  SD-2:\n    rule: "short"\n')
            (only,) = built.standing()
            self.assertEqual((only["id"], only["settles"], only["match"]), ("SD-1", ["ACME-7"], []))
            self.assertTrue(any("SD-2" in w and "left out" in w for w in built.warnings), built.warnings)
            with open(os.path.join(root, standing.FILE), "w", encoding="utf-8") as handle:
                handle.write("schema: 1\ndecisions:\n\tSD-1: x\n")
            self.assertIsNone(built.standing())
            self.assertTrue(any("is not read" in w for w in built.warnings))
        self.assertIn("standing", feed.MIRROR_ONLY, "only the lead reads it: the Status issue leaves it out when long")


if __name__ == "__main__":
    unittest.main()
