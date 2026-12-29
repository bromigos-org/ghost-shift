"""What the CI doctors count as red (schedule.still_counted): a failure whose trigger the
workflow still has, that no later run by hand has passed."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import schedule  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

PATH = ".github/workflows/lane-check.yml"


def run(which, conclusion, day, event="push"):
    return {"id": which * 100 + day, "workflow_id": which, "path": PATH, "event": event, "status": "completed", "conclusion": conclusion, "created_at": f"2026-12-{day:02}T00:00:00Z"}


class Files:
    def __init__(self, text):
        self.text, self.asked = text, 0

    def file_text(self, owner, repo, path, ref):
        self.asked += 1
        if isinstance(self.text, Exception):
            raise self.text
        return self.text, "sha"


class StillCounted(unittest.TestCase):
    def left(self, runs, text):
        self.gh, self.missed = Files(text), []
        return [r["id"] for r in schedule.still_counted(self.gh, "acme", "lab", "main", runs, self.missed)]

    def test_a_failure_counts_only_while_its_trigger_is_there(self):
        """the lab repository's lane check: a push failed on 30 November 2026, and it starts only by hand since."""
        push, timed = run(7, "failure", 1), run(7, "failure", 1, "schedule")
        for text, runs, counts in (("on:\n  workflow_dispatch:\n", [push], False), ("on: [push]\n", [push], True), ("on:\n  push:\n    branches: [main]\n", [push], True),
                                   ("on: workflow_dispatch\n", [timed], False), ("on:\n  schedule:\n    - cron: '0 0 * * 1'\n", [timed], True),
                                   ("on:\n  push:\n", [timed], False), (None, [push], False), ("on: {push: {}}\n", [push], True),
                                   ("on:\n  push:\n    tags: ['v*']\n", [push], False), ("on:\n  push:\n    branches: [release]\n", [push], False)):
            self.assertEqual(bool(self.left(runs, text)), counts, (text, runs[0]["event"]))

    def test_until_its_next_run(self):
        text = "on:\n  push:\n  workflow_dispatch:\n"
        red, by_hand = run(7, "failure", 5), run(7, "success", 6, "workflow_dispatch")
        self.assertEqual(self.left([by_hand, red], text), [by_hand["id"]])
        self.assertEqual(self.left([dict(by_hand, created_at="2026-12-04T00:00:00Z"), red], text)[-1], red["id"], "one before it says nothing")
        self.assertEqual(self.left([dict(by_hand, conclusion="failure"), red], text)[-1], red["id"])

    def test_a_pass_by_hand_clears_every_kind_before_it(self):
        text = "on:\n  push:\n  schedule:\n  workflow_dispatch:\n"
        push, timed, by_hand = run(7, "failure", 3), run(7, "failure", 5, "schedule"), run(7, "success", 6, "workflow_dispatch")
        self.assertEqual(self.left([by_hand, timed, push], text), [by_hand["id"]])
        self.assertEqual(self.left([timed, push], "on:\n  push:\n"), [push["id"]], "the schedule is gone, the push still counts")
        self.assertEqual(self.gh.asked, 1)

    def test_what_is_green_is_not_asked_about_and_what_cannot_be_read_counts(self):
        runs = [run(7, "skipped", 9), run(7, "success", 8), run(7, "failure", 7), run(8, "success", 3)]
        self.assertEqual((self.left(runs, None), self.gh.asked), ([r["id"] for r in runs], 0))
        red = run(7, "failure", 5)
        self.assertEqual(self.left([red], GitHubError(502, "GET", PATH, "away")), [red["id"]])
        self.assertEqual(self.missed, [f"{PATH}: 502"])
        self.assertEqual(self.left([dict(red, path="dynamic/pages/build"), run(8, "success", 3)], None), [red["id"], 803], "GitHub's own workflows have no file")


if __name__ == "__main__":
    unittest.main()
