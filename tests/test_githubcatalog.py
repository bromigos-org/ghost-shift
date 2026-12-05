"""A repository's catalog for a ticket filed as a GitHub issue
(scripts/agentlib/githubcatalog.py; docs/tickets.md "The tracker's catalog").

    python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import githubcatalog  # noqa: E402

ENGINE = ("agent-ready", "agent-filed", "agent-working")
LABELS = [{"name": "Engine"}, {"name": "agent-ready"}, {"name": "Agent-Filed"}, {"name": "design-ready"}, {"name": "from:x#1"}, {"name": "docs"}]
MILESTONES = [{"number": 1, "title": "Past", "due_on": "2026-11-01T00:00:00Z"}, {"number": 2, "title": "Soon", "due_on": "2026-12-05T00:00:00Z"},
              {"number": 3, "title": "Later", "due_on": "2027-01-10T00:00:00Z"}, {"number": 4, "title": "Undated", "due_on": None}]


class GitHubCatalog(unittest.TestCase):
    def test_the_catalog_has_the_repositorys_own_labels_and_milestones(self):
        made = githubcatalog.catalog(LABELS, MILESTONES, ENGINE, "2026-12-01", ["VESPER"])
        self.assertEqual(made, {"labels": ["Engine", "docs"], "modules": ["Later", "Past", "Soon", "Undated"], "estimates": [], "refs": [],
                                "roster": ["VESPER"], "cycles": ["current", "next"]})
        self.assertEqual(githubcatalog.catalog([], MILESTONES[:2], ENGINE, "2026-12-01")["cycles"], ["current"])
        self.assertEqual(githubcatalog.catalog([], [], ENGINE, "2026-12-01")["cycles"], [])

    def test_labels_are_found_by_the_repositorys_spelling_and_never_made(self):
        self.assertEqual(githubcatalog.labels_for(["engine", "agent-ready", "gone", "engine"], LABELS, ENGINE), (["Engine"], ["agent-ready", "gone"]))

    def test_the_milestone_by_title_else_by_cycle(self):
        self.assertEqual(githubcatalog.milestone_for({"module": "later", "cycle": "current"}, MILESTONES, "2026-12-01"), 3)
        self.assertEqual(githubcatalog.milestone_for({"module": "", "cycle": "current"}, MILESTONES, "2026-12-01"), 2)
        self.assertEqual(githubcatalog.milestone_for({"module": "", "cycle": "next"}, MILESTONES, "2026-12-01"), 3)
        self.assertIsNone(githubcatalog.milestone_for({"module": "nope", "cycle": ""}, MILESTONES, "2026-12-01"))
        self.assertIsNone(githubcatalog.milestone_for({"cycle": "next"}, MILESTONES[:2], "2026-12-01"))


if __name__ == "__main__":
    unittest.main()
