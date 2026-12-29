"""The scheduled runs over repositories that live on the lab's forge
(agentlib/homes.py): every test of tests/test_review_and_schedule.py's
schedule steps again, with its repositories there. Their tickets, checks and
files are read there and their tickets filed there; GitHub is asked nothing
about them, and this repository's records and digests stay where they are."""
import unittest
from unittest import mock

import fake_github as fx  # noqa: I001  (it puts scripts/ on the path)
import schedule
import test_review_and_schedule as both
from test_homes import NeverAsked, as_forge

from agentlib import homes, projects
from agentlib.forgeread import ForgeError

PLACES = "projects:\n" + "".join(f"  {name}:\n    status: paused\n    about: \"An app for testing.\"\n    visibility: {seen}\n    home: {home}\n" for name, seen, home in (
    ("app", "private", "forge"), ("site", "public", "forge"), ("paused", "private", "github"), ("old-archive", "private", "github"), ("theirs", "private", "github"), (fx.CONTROL, "private", "github")))


class OnForge(both.Schedule):
    def setUp(self):
        super().setUp()
        self.asked = []

        def by_pass(gh, cfg, variable="FORGE_READ_PASS_FILE", writes=False, registry=None):
            self.asked.append((variable, writes))
            there = as_forge(gh)
            return homes.ByHome(NeverAsked(gh, "app", "site"), there, projects.parse(PLACES), cfg.org, records=homes._records(cfg), write=there if writes else None)
        patcher = mock.patch.object(schedule.homes, "by_pass", by_pass)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        super().tearDown()
        self.assertLessEqual(set(self.asked), {("FORGE_READ_PASS_FILE", False), ("FORGE_WRITE_PASS_FILE", False), ("FORGE_WRITE_PASS_FILE", True)})

    def test_what_the_forge_answers_is_what_the_job_is_given(self):
        self.fill()
        ordinary = both.SCHEDULE_FILE.replace("may_file: 2\nauto_start: {auto}\n", "may_file: 0\n")
        _area, _everything, data = self.prepared(ordinary)
        there = {name: data(f"{name}.json") for name in ("app", "site")}
        self.assertEqual(self.asked, [("FORGE_READ_PASS_FILE", False)])
        with mock.patch.object(schedule.homes, "by_pass", lambda gh, *_a, **_k: gh):
            _area, _everything, data = self.prepared(ordinary)
        for name, found in there.items():
            here = data(f"{name}.json")
            # Releases are made on GitHub, from its copy: the one thing the job is told it wasn't given.
            self.assertEqual([p for p in found.pop("could_not_fetch") if not p.startswith("releases")], here.pop("could_not_fetch"))
            self.assertEqual({k: v for k, v in found.items() if k != "releases"}, {k: v for k, v in here.items() if k != "releases"}, name)

    def test_without_a_pass_the_job_is_told_and_github_is_not_asked(self):
        self.fill()

        def none(gh, cfg, *_a, **_k):
            return homes.ByHome(NeverAsked(gh, "app", "site"), ForgeError(0, "", "this job has no pass for it"), projects.parse(PLACES), cfg.org, records=homes._records(cfg))
        with mock.patch.object(schedule.homes, "by_pass", none):
            _area, _everything, data = self.prepared(both.SCHEDULE_FILE.replace("may_file: 2\nauto_start: {auto}\n", "may_file: 0\n"))
        self.assertIn("Could not be fetched", data("index.md"))
        self.assertEqual(data("app.json")["open_issues"], [])

    def test_the_settings_of_its_copy_on_github_say_nothing_about_it(self):
        self.fill()
        gh = schedule.homes.by_pass(self.gh, fx.cfg())
        found, notes = schedule.settings_findings(gh, fx.cfg(), [{"name": "app", "default_branch": "main", "security_and_analysis": {}}])
        self.assertEqual((found, notes), ([], ["settings not looked at: app lives on the lab's forge"]))


if __name__ == "__main__":
    unittest.main()
