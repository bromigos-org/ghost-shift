"""What the reviewer keeps finding (agentlib/repeats.py; docs/how-it-works.md,
"Repeated findings")."""

import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, SHA2, TIP

import work
from agentlib import markers, prompts, repeats
from agentlib.github import ACTIONS_BOT, GitHubError

STAND_IN = "Stand-in more generous than the real thing"


def line(sha, verdict, risk, reasons, repo="agents", issue=438, hours=1, error=""):
    return fx.ledger(repo, issue, sha, verdict, risk, error=error, reasons=reasons, at=markers.iso(NOW - timedelta(hours=hours)))


# 2026-12-01: four findings, every one a repeat the writer never
# acted on, the stand-in among them in each of its reviews (shortened).
AGENTS_438 = [
    line(SHA, "request_changes", "high", ["Redirects are not checked after the first URL.",
                                          f"{STAND_IN}: `tests/test_share_pictures.py:64` returns a picture for any URL.",
                                          "The image signature is accepted without decoding it."], hours=9),
    line(SHA2, "request_changes", "high", ["[prior] Redirects are not re-checked after the first URL.",
                                           f"[prior] {STAND_IN}: `tests/test_share_pictures.py:64` still answers every URL.",
                                           "[prior] Image metadata is read instead of screenshots."], hours=5),
    line(TIP, "request_changes", "high", ["[prior] Redirects are not re-checked after the first URL.",
                                          f"[prior] {STAND_IN}: `tests/test_share_pictures.py:64` still answers every URL.",
                                          "[prior] The image signature is accepted without decoding it."], hours=2),
]


def entries(*comments):
    return markers.ledger_entries(list(comments), ACTIONS_BOT)


class Headings(unittest.TestCase):
    def test_the_words_before_the_first_colon_after_the_tag(self):
        self.assertEqual(repeats.heading(f"[prior] {STAND_IN}: `a.py:3` accepts anything."), STAND_IN)
        self.assertEqual(repeats.heading("[new, medium] Fix without a failing reproduction: no test fails first."), "Fix without a failing reproduction")
        self.assertEqual(repeats.heading("Design judge, blocking: the cards overlap (where: after)."), "Design judge, blocking")
        for none in ("[new] `memory.py:257` records the note after the fence.", "The cards overlap. See: after", "[ok] Design judge: passed",
                     "[pass] Design judge: passed, 5 of 7.", "[fixed] Stand-in more generous than the real thing: fixed.", "", None, "x: y"):
            self.assertEqual(repeats.heading(none), "", none)

    def test_agents_438_shows_the_stand_in_it_kept_getting(self):
        self.assertEqual(repeats.top(entries(*AGENTS_438), "agents", NOW), [(STAND_IN, 3)])

    def test_top_five_of_thirty_days_in_one_repository_never_a_body(self):
        many = [line("abcdef0"[n] * 40, "request_changes", "medium", [f"Heading number {k}: body {n}." for k in range(min(n + 1, 7))], hours=n + 1)
                for n in range(7)]
        old = line("9" * 40, "request_changes", "medium", ["Heading number 6: long ago."] * 1, hours=24 * 31)
        elsewhere = line("8" * 40, "request_changes", "medium", ["Heading number 6: elsewhere."], repo="vector")
        approved = line("7" * 40, "approve", "low", ["Heading number 6: fine."])
        checks = line("6" * 40, "request_changes", "high", ["Heading number 6: the checks."], error="checks")
        found = repeats.top(entries(*many, old, elsewhere, approved, checks), "agents", NOW)
        self.assertEqual(found, [("Heading number 0", 7), ("Heading number 1", 6), ("Heading number 2", 5), ("Heading number 3", 4), ("Heading number 4", 3)])
        self.assertNotIn("body", repeats.lines(found))
        self.assertEqual(repeats.top(entries(AGENTS_438[0]), "agents", NOW), [], "once is not a repeat")


class InTheWritersPrompt(unittest.TestCase):
    def test_the_block_and_the_house_rule(self):
        with mock.patch.object(work.runtime, "ledger_comments", lambda control, cfg, title, *a, **k: list(AGENTS_438)), \
                mock.patch.object(work.runtime, "now", lambda: NOW):
            words = work.repeated_words(object(), fx.cfg(), {"repo": "agents", "issue": 438})
        block = words.partition("BEGIN REPEATED FINDINGS")[2].partition("END REPEATED FINDINGS")[0]
        self.assertIn(f"- {STAND_IN} (3 times)", block)
        self.assertNotIn("test_share_pictures", words, "never a finding's body")
        with mock.patch.object(work.runtime, "ledger_comments", mock.Mock(side_effect=GitHubError(502, "GET", "/x", "down"))):
            self.assertEqual(work.repeated_words(object(), fx.cfg(), {"repo": "agents", "issue": 438}), "")
        self.assertIn("A test double must refuse what the real thing refuses. Show the real thing's behaviour in the test, or cite where it is defined",
                      prompts.house_rules())


if __name__ == "__main__":
    unittest.main()


class StandInSources(unittest.TestCase):
    """What counts as enough for a stand-in of an outside service the run
    cannot call: the reviewer and the writer read the same standard."""

    def test_both_sides_read_the_documented_source_rule(self):
        root = os.path.join(os.path.dirname(work.__file__), "..", "prompts")
        texts = {name: open(os.path.join(root, name), encoding="utf-8").read() for name in ("review.md", "house-rules.md", "work-round.md", "review-round.md")}
        for name in texts:
            self.assertIn("published documentation", texts[name], name)
        self.assertIn('"Prove it against the live service" is never a reason to request changes for a run that has no access to it', texts["review.md"])
        self.assertIn("(its address, the API version and the date it was read)", texts["review.md"])
        self.assertIn("or when the stand-in has no source at all", texts["review.md"])
        self.assertIn("the address, the API version and the date you read it", texts["house-rules.md"])
