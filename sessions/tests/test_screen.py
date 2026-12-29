"""The store's name screen (sessions/screen.py; docs/pages.md, "Names are
not kept"): what it takes out, what it keeps, and what it says it did."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import screen  # noqa: E402


class ScreenTest(unittest.TestCase):
    def screen(self, text, allowed=("Nick Ward", "kestrel")):
        s = screen.Screen(allowed=allowed)
        return s(text), s.taken

    def test_names_out(self):
        for text, want in (
            ("Call Sarah about the refund", "Call [name taken out] about the refund"),
            ("Sarah Lopez to send the deck", "[name taken out] to send the deck"),
            ("Follow up with Jennifer's team", "Follow up with [name taken out] team"),
            ("Ms Rivera wants a demo", "[name taken out] wants a demo"),
            ("ask Will about pricing", "ask [name taken out] about pricing"),
            ("Carol to send the invoice to Bob Smith", "[name taken out] to send the invoice to [name taken out]"),
        ):
            self.assertEqual(self.screen(text)[0], want, text)

    def test_contact_details_out(self):
        out, taken = self.screen("email jane.doe@example.com, call (661) 555-0134 or +44 20 7946 0958; ping @jdoe")
        self.assertEqual(out, "email [email taken out], call [phone number taken out] or [phone number taken out]; ping [handle taken out]")
        self.assertEqual([t["what"] for t in taken], ["email", "phone", "phone", "handle"])

    def test_kept(self):
        for text in ("Will we ship by May?", "Mark the PR as ready", "Grant Applications Review", "Hope the funnel holds",
                     "Revenue rose 12% to 1,234,567 on 2026-11-30", "Meta ads up 5% in Lancaster", "Claude and VECTOR drafted it",
                     "Nick to review; @kestrel picks it up", "Page views doubled", "Funnel Health", "Signups 120 against 3,400 visits"):
            out, taken = self.screen(text)
            self.assertEqual((out, taken), (text, []), text)

    def test_a_name_is_a_whole_word_never_the_tail_of_one(self):
        # A brand in camel case keeps its tail ("In", "Nova" are given names on their own).
        for text in ("CAPT playbooks, by LinkedIn, 19 Sep 2026", "a paper from SambaNova and others", "GitHub Copilot memory"):
            self.assertEqual(self.screen(text), (text, []), text)
        # A surname with an inner capital is read whole, so a name before it still goes with it.
        self.assertEqual(self.screen("Call Sarah McDonald today")[0], "Call [name taken out] today")

    def test_a_markdown_line_start_is_a_sentence_start(self):
        # A list item or a heading starts a sentence, so a common word that is also a given
        # name ("An", "In") stays there, as it does at the start of any sentence.
        for text in ("- An acceptance contract written before code", "+ In the lab only", "## In words", "### Will it ship?",
                     "Done:\n- An item\n  - In a sub-list"):
            self.assertEqual(self.screen(text), (text, []), text)
        # A person's name at the start of a list item still goes, and a dash inside a line is no list.
        self.assertEqual(self.screen("- Sarah Lopez to send the deck")[0], "- [name taken out] to send the deck")
        self.assertEqual(self.screen("the notes - An idea")[0], "the notes - [name taken out] idea")

    def test_a_pronoun_or_an_exclamation_before_a_capitalised_word_is_no_name(self):
        for text in ("What we take from Oh My OpenAgent", "Oh My Zsh themes", "my notes on My Team"):
            self.assertEqual(self.screen(text), (text, []), text)
        self.assertEqual(self.screen("Oh, call Sarah")[0], "Oh, call [name taken out]")

    def test_an_allowed_name_stays_and_what_is_not_caught(self):
        self.assertEqual(self.screen("Sarah to review", allowed=("sarah",))[0], "Sarah to review")
        # Said plainly in the docs and where people type: a surname alone, or a name in lower case.
        self.assertEqual(self.screen("Lopez to review")[0], "Lopez to review")
        self.assertEqual(self.screen("call sarah")[0], "call sarah")

    def test_the_business_own_names_stay_whole(self):
        # A plan called "Studio Max": "Max" is a given name, but here it is the plan's.
        own = ("Studio Max", "Studio Min", "Starter", "Pro", "Business Starter")
        s = screen.Screen(own=own)
        for text in ("a 3rd Studio Max sub", "Upgrade them to Studio Max now", "Studio Max or Studio Min?", "studio max plan", "Studio  Max"):
            self.assertEqual(s(text), text, text)
        self.assertEqual(s.taken, [])
        # Without the list, the same words lose the plan's name: what the business list fixes.
        self.assertEqual(self.screen("a 3rd Studio Max sub")[0], "a 3rd Studio [name taken out] sub")

    def test_a_capitalised_word_after_an_own_name_prefix_is_the_name_s(self):
        s = screen.Screen(own=("Studio Max",))
        # "Studio Mid" is not listed, but "Studio" starts a listed name: the word after it is a plan's, not a person's.
        for text in ("Move them to Studio Mid", "Studio Abigail", "the Studio  Grace tier"):
            self.assertEqual(s(text), text, text)
        # Only as the business spells it, and only right after it.
        self.assertEqual(s("our studio Sarah booked"), "our studio [name taken out] booked")
        self.assertEqual(s("Studio, call Sarah"), "Studio, call [name taken out]")

    def test_an_own_name_keeps_only_itself(self):
        s = screen.Screen(own=("Studio Max",))
        # "Max" elsewhere is still a person's name, and so is a name beside a plan's.
        self.assertEqual(s("Max Jones bought Studio Max"), "[name taken out] bought Studio Max")
        self.assertEqual(s("Studio Max for Sarah Lopez"), "Studio Max for [name taken out]")
        self.assertEqual([t["word"] for t in s.taken], ["Max Jones", "Sarah Lopez"])

    def test_html_text_only(self):
        s = screen.Screen()
        self.assertEqual(s.html('<p style="font-family: Georgia">Call Sarah</p>'), '<p style="font-family: Georgia">Call [name taken out]</p>')

    def test_said_back_never_silent(self):
        _out, taken = self.screen("Call Sarah")
        self.assertEqual(taken, [{"what": "name", "word": "Sarah"}])
        self.assertEqual(screen.WHY, "customers' names are not kept here")

    def test_lists_are_vendored_with_their_source(self):
        with open(os.path.join(os.path.dirname(HERE), "screen_names.txt"), encoding="utf-8") as handle:
            head = handle.read(600)
        self.assertIn("U.S. Census Bureau", head)
        self.assertIn("public domain", head)
        self.assertGreater(len(screen.GIVEN), 5000)
        self.assertEqual(len(screen.SURNAMES), 5000)


if __name__ == "__main__":
    unittest.main()
