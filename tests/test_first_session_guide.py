"""docs/first-session.md: the first-session guide's contract after ghost moved
out of Ghost Shift into its own repository (bromigos-org/ghost).

The lead narrowed this ticket (2026-12-08): Ghost Shift no longer holds the ghost
CLI source or its release build, so this checkout's job is a clear path to the
standalone tool. It does NOT require proving the one-line installer works, and the
guide must not claim it does. Reads the real file, no network."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = os.path.join(ROOT, "docs", "first-session.md")


def guide_text():
    with open(GUIDE, encoding="utf-8") as handle:
        return handle.read()


class LinksToTheStandaloneTool(unittest.TestCase):
    def test_points_at_bromigos_org_ghost(self):
        text = guide_text()
        self.assertIn("bromigos-org/ghost", text,
                      "the guide must link to ghost's own repository")

    def test_says_ghost_is_installed_separately(self):
        text = " ".join(guide_text().split())
        self.assertRegex(text, r"separate",
                         "the guide must explain Ghost is installed separately")
        self.assertRegex(text, r"(?i)this repository does not carry",
                         "the guide must say this repository does not ship the ghost command")


class DropsTheOldInstallSteps(unittest.TestCase):
    def test_no_clone_ghost_shift_or_symlink_the_cli(self):
        text = " ".join(guide_text().split())
        self.assertIsNone(
            re.search(r"(?i)clone.*ghost-shift", text),
            "the guide must not tell users to clone Ghost Shift to get ghost")
        self.assertIsNone(
            re.search(r"(?i)symlink|ln -s", text),
            "the guide must not tell users to symlink the ghost CLI")


class MakesNoInstallerClaim(unittest.TestCase):
    def test_does_not_claim_a_verified_one_line_install(self):
        text = guide_text()
        for phrase in ("tested in an empty home", "verified install", "installs cleanly",
                       "runs in an empty home"):
            self.assertNotIn(phrase, text.lower(),
                             f"the guide must not claim the installer works ({phrase})")


if __name__ == "__main__":
    unittest.main()
