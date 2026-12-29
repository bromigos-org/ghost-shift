"""Which of the tracker's tickets look alike (agentlib/trackerpile.py)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import trackerpile as pile  # noqa: E402


def groups(*titles):
    return [[row["ref"] for row in group] for group in pile.alike([{"ref": f"ACME-{n}", "title": title} for n, title in enumerate(titles, 1)])]


class Alike(unittest.TestCase):
    def test_what_copying_added_to_a_title_is_not_read(self):
        self.assertEqual(pile.base("Builder: Fix the  parser (ACME-1) (ACME-2)"), "fix the parser")
        self.assertEqual(groups("Fix the review findings", "Builder: Fix the review findings (ACME-1)"), [["ACME-1", "ACME-2"]])

    def test_the_same_work_in_other_words(self):
        paint = [f"Paint wall {n} in the colour of room number{n}" for n in range(10, 12)]
        found = groups("Switch the browser board from polling to the store change stream", "Switch the board from polling to the store event stream",
                       "Name the disks after their machines", *paint)
        self.assertEqual(found[0], ["ACME-1", "ACME-2"])
        self.assertNotIn("ACME-3", [ref for group in found for ref in group])


if __name__ == "__main__":
    unittest.main()
