"""A brief that restates a section of another file (`mirrors` in a schedule
file): the shift doctor compares the section with the fingerprint taken
when the copy was made and files one ticket in this repository when they
differ (docs/schedules.md, docs/shift-doctor.md "Mirrors"). No network."""

import os
import tempfile
import unittest
from unittest import mock

from fake_github import CONTROL, NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, schedules

SOURCE = "# Stack\n\n## What runs now\n\n| Model |\n|---|\n| Qwen3.8-Flash-Next |\n\n## Plan\n\nlater\n"


def job(extra: str) -> str:
    return f"---\nname: Watch\nwhen: mon 07:00\ntools: [web]\n{extra}---\nSay what changed in the models this week.\n"


class Mirrors(unittest.TestCase):
    def test_the_fingerprint_ignores_spacing_but_not_words(self):
        section = schedules.markdown_section(SOURCE, "what runs now")
        self.assertEqual(section, "## What runs now\n\n| Model |\n|---|\n| Qwen3.8-Flash-Next |\n")
        self.assertEqual(schedules.section_sha256(section), schedules.section_sha256("\n" + section.replace("|\n", "|   \n") + "\n\n"))
        self.assertNotEqual(schedules.section_sha256(section), schedules.section_sha256(section.replace("Qwen3.8", "Qwen3.9")))

    def test_the_keys_go_together(self):
        sha = "a" * 64
        self.assertEqual(schedules.parse("w", job(f"mirrors: \"lab:docs/stack.md#What runs now\"\nmirrors_sha256: {sha}\n")).mirrors_sha256, sha)
        for extra in (f"mirrors_sha256: {sha}\n", "mirrors: \"lab:docs/stack.md#What runs now\"\n", f"mirrors: \"lab:docs/stack.md\"\nmirrors_sha256: {sha}\n",
                      "mirrors: \"lab:docs/stack.md#X\"\nmirrors_sha256: short\n"):
            with self.assertRaises(schedules.ScheduleError, msg=extra):
                schedules.parse("w", job(extra))

    def collect(self, extra: str, text):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "watch.md"), "w", encoding="utf-8") as handle:
                handle.write(job(extra))
            collector = doctor_steps.Collector(mock.Mock(), "acme", [], NOW, lab_repo="lab", control_repo=CONTROL)
            with mock.patch.object(doctor_steps, "_raw_file", return_value=text):
                return collector.mirrors(directory), collector.problems

    def test_a_changed_or_missing_section_is_one_ticket_here(self):
        now = schedules.section_sha256(schedules.markdown_section(SOURCE, "What runs now"))
        same, problems = self.collect(f"mirrors: \"lab:docs/stack.md#What runs now\"\nmirrors_sha256: {now}\n", SOURCE)
        self.assertEqual((same[0]["actual"], same[0]["found"], problems), (now, True, []))
        self.assertEqual(doctor.check_mirrors({"control_repo": CONTROL, "mirrors": same}), [])
        stale, _ = self.collect(f"mirrors: \"lab:docs/stack.md#What runs now\"\nmirrors_sha256: {'b' * 64}\n", SOURCE)
        (finding,) = doctor.check_mirrors({"control_repo": CONTROL, "mirrors": stale})
        self.assertEqual((finding.action, finding.repo, finding.key, finding.check), ("ticket", CONTROL, "mirrors:watch", "mirrors"))
        self.assertIn("schedules/watch.md", finding.ticket_body)
        self.assertIn("never host names", finding.ticket_body)
        gone, _ = self.collect(f"mirrors: \"lab:docs/stack.md#Renamed\"\nmirrors_sha256: {now}\n", SOURCE)
        (finding,) = doctor.check_mirrors({"control_repo": CONTROL, "mirrors": gone})
        self.assertIn("no longer in the file", finding.summary)
        # Not one ticket per run: the fingerprint of the finding stays while the section does.
        self.assertEqual(doctor.check_mirrors({"control_repo": CONTROL, "mirrors": stale})[0].fingerprint, doctor.check_mirrors({"control_repo": CONTROL, "mirrors": stale})[0].fingerprint)

    def test_this_businesss_mirrors_load(self):
        for job_ in schedules.load_all(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules")):
            if job_.mirrors:
                self.assertIn("web", job_.tools, f"{job_.id}: a job that can read files reads them itself")


if __name__ == "__main__":
    unittest.main()
