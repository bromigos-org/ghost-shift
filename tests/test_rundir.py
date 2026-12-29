"""A scheduled model run's folder, kept to its snapshot (agentlib/rundir.py)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import rundir

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
import secretpaths  # noqa: E402


def tree(root: str, files: dict) -> str:
    for rel, text in files.items():
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    return root


class Shapes(unittest.TestCase):
    def test_the_same_list_as_the_brokers(self):
        self.assertEqual(rundir.SECRET_PATH_RE.pattern, secretpaths.SECRET_PATH_RE.pattern)


class Refusal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def test_a_snapshot_alone_is_fine_and_listed(self):
        tree(self.root, {"_feeds.json": "{}", "index.md": "", "repos/app.json": "{}", "notes.sops.yaml": ""})
        self.assertEqual(rundir.refusal(self.root), "")
        self.assertEqual(rundir.listing(self.root), ["_feeds.json", "index.md", "notes.sops.yaml", "repos/app.json"])

    def test_secret_shapes_are_refused_by_name(self):
        for name in (".env", ".env.production", ".npmrc", "deploy/id_ed25519", "config/credentials.json", ".aws/config"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                tree(root, {"_feeds.json": "{}", name: "x"})
                said = rundir.refusal(root)
                self.assertIn("shaped like a secret's", said)
                self.assertIn("the model was not started", said)

    def test_a_link_is_refused(self):
        tree(self.root, {"_feeds.json": "{}"})
        os.symlink("/etc/hostname", os.path.join(self.root, "host.txt"))
        self.assertIn("symbolic link", rundir.refusal(self.root))
        self.assertEqual(rundir.listing(self.root), ["_feeds.json"])


class Leftovers(unittest.TestCase):
    """The empty `.env*` mount points the CLI's sandbox leaves (2026-12-07 wrap-up)."""

    def test_only_new_empty_secret_shaped_files_go(self):
        with tempfile.TemporaryDirectory() as root:
            tree(root, {"_meeting.md": "x", "old/.env": ""})
            before = rundir.listing(root)
            tree(root, {".env": "", ".env.development.local": "", ".env.local": "TOKEN=x\n", "notes.md": "", "sub/.npmrc": ""})
            os.symlink("/etc/hostname", os.path.join(root, ".env.test"))
            removed = rundir.clear_leftovers(root, before)
            self.assertEqual(sorted(removed), [".env", ".env.development.local", "sub/.npmrc"])
            self.assertTrue(os.path.exists(os.path.join(root, ".env.local")), "a file with content is never removed")
            self.assertTrue(os.path.exists(os.path.join(root, "old/.env")), "one there before the run is left")
            self.assertTrue(os.path.lexists(os.path.join(root, ".env.test")), "a link is left")
            self.assertTrue(os.path.exists(os.path.join(root, "notes.md")))
            said = rundir.refusal(root)
            self.assertIn("`.env.local`", said)
            self.assertIn("symbolic link", said)

    def test_no_listing_removes_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            tree(root, {".env": ""})
            self.assertEqual(rundir.clear_leftovers(root, None), [])
            self.assertIn("shaped like a secret's", rundir.refusal(root))


class Deny(unittest.TestCase):
    def test_everything_beside_the_folder_and_above_it_and_the_runners_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.realpath(tmp)
            tree(root, {"runner/.credentials": "", "runner/bin/x": "", "runner/_work/agents/repo.txt": "",
                        "runner/_work/_temp/schedule-home/h": "", "runner/_work/_temp/schedule-area/prompt.md": "",
                        "runner/_work/_temp/schedule-area/control/s.py": "", "runner/_work/_temp/schedule-area/data/_feeds.json": ""})
            data = os.path.join(root, "runner", "_work", "_temp", "schedule-area", "data")
            runner_root = rundir.runner_root_of(os.path.join(root, "runner", "_work", "_temp"))
            self.assertEqual(runner_root, os.path.join(root, "runner"))
            deny = rundir.deny_settings(data, runner_root)["permissions"]["deny"]
            for path in ("runner/_work/_temp/schedule-area/prompt.md", "runner/_work/_temp/schedule-area/control", "runner/_work/_temp/schedule-home",
                         "runner/_work/agents", "runner/bin", "runner/.credentials", "runner/.runner"):
                self.assertIn(f"Read(/{root}/{path})", deny, path)
                self.assertIn(f"Read(/{root}/{path}/**)", deny, path)
            self.assertIn("Read(//home/runner/.credentials_rsaparams)", deny)
            for kept in (data, os.path.dirname(data), os.path.join(root, "runner", "_work")):
                self.assertNotIn(f"Read(/{kept})", deny, "the folder and the folders above it are not denied whole")


class ListedNote(unittest.TestCase):
    ANSWER = ("TL;DR\n- x\n\nOdd:\n- The data folder holds `.env`, `.env.production`, `.npmrc` and similar files next to `_feeds.json`. "
              "They were not opened.\n\nIdeas: change `scripts/agentlib/planner.py` (a repository file).\n")

    def test_a_made_up_file_reads_as_made_up(self):
        note = rundir.listed_note(self.ANSWER, ["_feeds.json"])
        self.assertIn("as the system listed it before the model started:** `_feeds.json`.", note)
        self.assertIn("Named in this digest but not in it: `.env`, `.env.production`, `.npmrc`.", note)
        self.assertNotIn("planner.py", note, "a line not about the folder names nothing")

    def test_a_true_claim_shows_the_listing_only(self):
        note = rundir.listed_note("Could not read `_feeds.json` past its first feed.", ["_feeds.json", "index.md"])
        self.assertIn("`_feeds.json`, `index.md`.", note)
        self.assertNotIn("Named in this digest but not in it", note)

    def test_a_line_under_odd_counts(self):
        note = rundir.listed_note("Odd:\n- `credentials.json` sits beside the feeds.\n\nIdeas: `x.py`", ["_feeds.json"])
        self.assertIn("Named in this digest but not in it: `credentials.json`.", note)
        self.assertNotIn("x.py", note)

    def test_nothing_without_a_claim_or_a_listing(self):
        self.assertEqual(rundir.listed_note("All green. See `docs/x.md`.", ["a.json"]), "")
        self.assertEqual(rundir.listed_note(self.ANSWER, None), "")


if __name__ == "__main__":
    unittest.main()
