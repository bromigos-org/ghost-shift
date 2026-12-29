"""The digests a scheduled job reads after the control repository moved to the lab's forge (docs/schedules.md, "On the lab forge"):
those filed there and those still at GitHub, as one list."""

import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import schedule  # noqa: E402
from agentlib import carryforward, wrapup  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

CFG = SimpleNamespace(org="o", control_repo="agents", label=lambda name: name)
NOW = datetime(2026, 12, 28, 14, 0, tzinfo=timezone.utc)


def digest(number, day, job="call-wrapup", body="text", login="github-actions[bot]"):
    return {"number": number, "title": f"{job}: 2026-12-{day}", "created_at": f"2026-12-{day}T12:00:00Z", "user": {"login": login}, "body": body,
            "labels": [{"name": "digest"}, {"name": f"schedule:{job}"}], "html_url": f"https://x.example/{number}"}


class Digests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.asked, self.here, self.there = [], [], []
        self.github = SimpleNamespace(timeout=30)
        schedule._UNREAD.clear()
        self.addCleanup(schedule._UNREAD.clear)

    def on(self, place):
        """This job's place, its own client `here`, and GitHub's as the one that may read what stayed there."""
        def listed(client, owner, repo, label=None, state="all", since=None):
            self.asked.append((client, owner, repo, label, state, since))
            found = self.there if client is self.github else self.here
            if isinstance(found, Exception):
                raise found
            return [i for i in found if label in [n["name"] for n in i["labels"]] and (since is None or i["created_at"] >= since)]
        client = lambda variable, leftovers=False: self.github if (variable, leftovers) == ("GH_TOKEN", True) else self.fail("another client")  # noqa: E731
        stack = [mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}), mock.patch.object(schedule.runtime, "labelled_issues", listed),
                 mock.patch.object(schedule.runtime, "github_from_env", client), mock.patch.object(schedule.runtime, "ledger_comments", return_value=[]), mock.patch.object(schedule.runtime, "now", lambda: self.now)]
        for patch in stack:
            patch.start()
            self.addCleanup(patch.stop)

    def test_both_places_one_list_newest_first(self):
        self.on("forge")
        self.here, self.there = [digest(100007, 27)], [digest(812, 28), digest(700, 26)]
        self.assertEqual([i["number"] for i in schedule.digests_of("here", CFG, "schedule:call-wrapup", "2026-12-20T00:00:00Z")], [812, 100007, 700])
        self.assertEqual(self.asked, [(client, "o", "agents", "schedule:call-wrapup", "all", "2026-12-20T00:00:00Z") for client in ("here", self.github)])
        self.assertEqual(self.github.timeout, schedule.DIGESTS_TIMEOUT)

    def test_at_github_nothing_changes(self):
        self.on("")
        self.here = [digest(700, 26), digest(812, 28)]
        self.assertEqual([i["number"] for i in schedule.digests_of("here", CFG, "digest")], [700, 812], "as the list came")
        self.assertEqual([a[0] for a in self.asked], ["here"])

    def test_a_brief_before_a_call_starts_from_the_wrap_up_left_at_github(self):
        self.on("forge")
        self.there = [digest(812, 26, body=self.wrapped("2026-12-26")), digest(700, 20, body=self.wrapped("2026-12-20"))]
        self.assertEqual(self.carry()["call"]["date"], "2026-12-26")
        self.here = [digest(100007, 27, body=self.wrapped("2026-12-27"))]          # a wrap-up made here since
        self.assertEqual(self.carry()["call"]["date"], "2026-12-27")

    def wrapped(self, day):
        return wrapup.block("0123456789abcdef", day, None, [])

    def carry(self):
        with tempfile.TemporaryDirectory() as folder:
            schedule.write_carry(CFG, "here", SimpleNamespace(carry_forward="call-wrapup"), folder)
            with open(os.path.join(folder, carryforward.FILE), encoding="utf-8") as handle:
                return json.load(handle)

    def test_the_night_s_brief_sees_the_jobs_that_still_write_at_github(self):
        self.on("forge")
        self.here, self.there = [digest(100007, 27, "shift-doctor")], [digest(812, 27, "docs-keeper"), digest(813, 27, "ideas-scout"), digest(814, 27, "docs-keeper", login="someone")]
        seen = schedule.snapshot_control(CFG, "here", NOW, only=("shift-doctor", "docs-keeper"))
        self.assertEqual(sorted(i["number"] for i in seen["digests_last_8_days"]), [812, 100007])

    def test_without_github_the_job_goes_on_with_the_forge_s_list_and_says_so(self):
        self.on("forge")
        self.here, self.there = [digest(100007, 27, body=self.wrapped("2026-12-27"))], GitHubError(503, "GET", "/x", "away")
        with redirect_stdout(io.StringIO()) as log:
            seen, carry = schedule.snapshot_control(CFG, "here", NOW), self.carry()
        self.assertEqual([i["number"] for i in seen["digests_last_8_days"]], [100007])
        self.assertEqual((seen["could_not_fetch"], carry["could_not_fetch"]), (["the digests still at GitHub: 503"], "the digests still at GitHub: 503"))
        self.assertEqual(carry["call"]["date"], "2026-12-27", "what the forge has is used")
        self.assertEqual(log.getvalue().count("::warning::The digests still at GitHub could not be read"), 1)
        self.assertEqual([a[0] for a in self.asked].count(self.github), 1, "asked once, never again in this process")

    def test_without_github_and_with_none_here_the_brief_says_what_is_missing(self):
        self.on("forge")
        self.there = GitHubError(0, "GET", "/x", "network error")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.carry(), {"call": None, "could_not_fetch": "the digests still at GitHub: 0"})

    def test_the_forge_s_own_list_is_still_an_error(self):
        self.on("forge")
        self.here = GitHubError(503, "GET", "/x", "the forge is away")
        self.assertRaises(GitHubError, schedule.digests_of, "here", CFG, "digest")

    def test_the_double_reading_ends_by_itself(self):
        self.on("forge")
        self.here, self.there = [digest(100007, 27)], [digest(812, 28)]
        for self.now, wanted in ((schedule.DIGESTS_AT_GITHUB_UNTIL - timedelta(seconds=1), [812, 100007]), (schedule.DIGESTS_AT_GITHUB_UNTIL, [100007])):
            self.assertEqual([i["number"] for i in schedule.digests_of("here", CFG, "digest")], wanted)

    def test_no_job_lists_digests_another_way(self):
        with open(schedule.__file__, encoding="utf-8") as handle:
            text = handle.read()
        self.assertEqual(re.findall(r"labelled_issues\([^\n]*(?:f\"schedule:|label\(\"digest\"\))[^\n]*", text), [])


if __name__ == "__main__":
    unittest.main()
