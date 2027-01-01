"""The case control#5526 reports, end to end through the project keeper's
file job: a proposal that names two valid paths, one on the project's
default branch and one not. The digest must name only the missing one, and
never say the proposal names no file. The file list is written and read
back by projecthealth's own write_files and read_files (the prepare job's
`_projectfiles.json`), so the file job reads it as it does in a run.

The refused-path half (a path a ticket may not carry, said as "names no
file" until this change) is tests/test_keeper_pathless.py."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import schedule as sched  # noqa: E402
import test_keeper_pathless as pathless  # noqa: E402
from agentlib import projecthealth  # noqa: E402

MIXED = dict(pathless.WITH_PATHS, paths=["main.go", "config.go"])


class MixedPaths(unittest.TestCase):
    def plan(self, raw, files):
        """plan_tickets as test_keeper_pathless runs it, with the project's
        file list holding `files`."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        projecthealth.write_files([{"project": "tool", "branch": "master", "complete": True, "why": "", "paths": list(files)}], folder)
        listings = projecthealth.read_files(folder)
        self.assertIsNotNone(listings)
        with mock.patch.object(sched, "archived_files", lambda: listings):
            return pathless.PathlessKeeperProposals.plan(self, raw)

    def test_one_file_there_and_one_missing_names_only_the_missing_one(self):
        planned = self.plan([MIXED], ["main.go", "README.md"])
        said = [n for n in planned["notes"] if n.startswith(f'"{MIXED["title"]}"')]
        self.assertEqual(said, [f'"{MIXED["title"]}": not on tool\'s default branch: `config.go` (a file the change adds, or a wrong path)'])
        self.assertFalse(any("names no file" in n for n in planned["notes"]))
        self.assertFalse(any("paths it names were refused" in n for n in planned["notes"]))
        self.assertFalse(any("`main.go`" in n for n in planned["notes"]), "the file that is there is not named as missing")
        # It is not held back for its paths: it goes on its way.
        self.assertEqual([m["title"] for m in planned["scheduled"]], [MIXED["title"]])

    def test_both_files_there_says_nothing_of_them(self):
        planned = self.plan([MIXED], ["main.go", "config.go"])
        self.assertFalse([n for n in planned["notes"] if n.startswith(f'"{MIXED["title"]}"')], planned["notes"])


if __name__ == "__main__":
    unittest.main()
