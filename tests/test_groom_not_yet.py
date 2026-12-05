"""Grooming never promotes a ticket whose own text says it cannot start yet,
and lab-only art waits on the lab (decided 2026-12-01). That night a world's
scene was promoted to a ghost before its concept board was chosen; the run
could not reach the lab's image models and stopped as "cannot be done
honestly". The texts are the tracker's own, shortened."""

import unittest

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

from agentlib import groom

SCENE = ("<h3>What this is</h3><p>Paint Cinder's full desktop scene from the chosen board, on the lab's own models.</p>"
         "<h3>Why it matters</h3><p>Every post has its world.</p><p>Done when: backgrounds/layers and comp.webp are in the theme.</p>"
         "<p>Who can start it: Not yet: it follows \"Cinder 2. Three concept boards\".</p>"
         "<p>Made on the lab only: every image comes from the lab's own models (art.toml lab_only = true), no cloud image service.</p>")
BOARDS = ("<h3>What this is</h3><p>Three different takes on the Low Note, painted on the lab's own image models.</p>"
          "<p>Done when: three boards differ; each recipe is in art.toml (lab_only = true).</p>")
THEME = ("<h3>What this is</h3><p>A bromigOS colour theme in the Catppuccin palette.</p><p>Done when: a colour theme with colors.toml and a preview.</p>"
         "<p>Who can start it: a ghost, in the public repository bromigOS.</p>")
UNPLANNED = ("<h3>What this is</h3><p>Add llama.cpp as a managed option.</p><p>Done when: a packaged llama-server.</p>"
             "<p>Who can start it: No. Nobody is assigned and it has no ghost-ready label; it waits to be planned.</p>")


def reasons(html: str, title: str = "A ticket") -> list:
    """Its reasons, leaving out the ticket standard's (these texts are cut short)."""
    fields = groom.parse_text(title, html)
    return [r for r in groom.reasons(fields, {"written_by": [{"role": 20}]}, "app", {"name": "app", "private": True}, None, set(), 20000) if r != "style"]


FACTION = ("<h3>What this is</h3><p>The lead creates a channel for each line of work, groups channels into categories and pins the line's pages."
           "</p><p>Emoji and art are made on the lab only.</p><p>Done when: channels follow the tracker's lines of work.</p>")


class NotYet(unittest.TestCase):
    def test_a_ticket_that_says_not_yet_is_never_ready(self):
        found = reasons(SCENE, "Paint Cinder's full desktop scene on the lab")
        self.assertIn("not-yet", found)
        self.assertIn("lab-art", found)

    def test_lab_only_art_waits_on_the_lab(self):
        found = reasons(BOARDS, "Paint three different concept boards for Lowtown")
        self.assertEqual(found, ["lab-art"])
        self.assertIn("waits on the lab", groom.REASON_WORDS["lab-art"])

    def test_art_in_passing_is_not_lab_art(self):
        # 1 Dec 2026: a faction feature that mentions its emoji are made on the lab.
        self.assertEqual(reasons(FACTION, "Let the lead agent set up and run a company's faction: channels"), [])

    def test_ordinary_tickets_are_untouched(self):
        self.assertEqual(reasons(THEME), [])
        self.assertEqual(reasons(UNPLANNED), [], "the tracker's stock 'No. ... waits to be planned' is grooming's own job")


if __name__ == "__main__":
    unittest.main()
