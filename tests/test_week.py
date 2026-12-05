"""A digest's window, decided by code (scripts/agentlib/week.py; docs/schedules.md
"The window"): what merged, closed and newly opened in the last N days,
listed in prepare from the snapshot, rendered under the model's summary,
and the only links a windowed digest may cite.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import schedule  # noqa: E402
from agentlib import config, handoff, schedules, week  # noqa: E402

NOW = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
BOT = "acme-agents[bot]"
URL = "https://github.com/acme/app/"
REPOS = {"app": {
    "closed_in_last_14_days": [
        {"number": 212, "title": "board: the drafted job is on plan tokens", "author": BOT, "url": URL + "pull/212", "created_at": "2026-11-28T10:00:00Z",
         "closed_at": "2026-11-29T10:00:00Z", "merged_at": "2026-11-29T10:00:00Z"},
        {"number": 96, "title": "Lab catalog: weekly refresh 2026-10-09", "author": "nick", "url": URL + "issues/96", "created_at": "2026-10-09T10:00:00Z",
         "closed_at": "2026-10-10T10:00:00Z"},
        {"number": 178, "title": "release: v0.1.6-rc1", "author": "nick", "url": URL + "pull/178", "created_at": "2026-10-20T10:00:00Z",
         "closed_at": "2026-10-21T10:00:00Z", "merged_at": "2026-10-21T10:00:00Z"},
        {"number": 211, "title": "account: stay signed in", "author": "nick", "url": URL + "pull/211", "created_at": "2026-11-27T10:00:00Z",
         "closed_at": "2026-11-27T12:00:00Z", "merged_at": None},
        {"number": 207, "title": "Old bug fixed", "author": "nick", "url": URL + "issues/207", "created_at": "2026-11-01T10:00:00Z", "closed_at": "2026-11-28T10:00:00Z"},
    ],
    "releases": [{"tag": "v1.0.67", "name": "v1.0.67", "url": "https://github.com/acme/app/releases/tag/v1.0.67", "published_at": "2026-11-28T10:00:00Z"},
                 {"tag": "v0.9", "name": "v0.9", "url": "https://github.com/acme/app/releases/tag/v0.9", "published_at": "2026-10-01T10:00:00Z"}],
    "open_issues": [{"number": 205, "title": "main is broken: a workflow's latest run failed", "author": BOT, "url": URL + "issues/205",
                     "created_at": "2026-11-29T08:00:00Z"},
                    {"number": 169, "title": "main is broken (October)", "author": BOT, "url": URL + "issues/169", "created_at": "2026-10-15T08:00:00Z"}],
}}


class Window(unittest.TestCase):
    def test_only_the_window_and_an_open_issue_is_never_shipped(self):
        listed = week.compute(REPOS, NOW, 7, BOT, ghost_prs={("app", 212)})
        (repo,) = listed["repos"]
        self.assertEqual([i["number"] for i in repo["merged"]], [212], "October's merge and a closed-unmerged pull request are not shipped")
        self.assertEqual(repo["closed_issue_count"], 1, "only the issue closed in the window")
        self.assertEqual([i["number"] for i in repo["open_problems"]], [205], "an issue opened in October is not this week's problem")
        self.assertEqual(listed["totals"], {"merged": 1, "merged_by_ghosts": 1, "closed_issues": 1, "open_problems": 1})
        text = week.render(listed)
        for old in ("Lab catalog: weekly refresh 2026-10-09", "v0.1.6-rc1", "October", "/issues/96", "/pull/178"):
            self.assertNotIn(old, text)
        self.assertIn("Merged:\n- [board: the drafted job is on plan tokens](https://github.com/acme/app/pull/212) (ghost)", text)
        self.assertIn("1 pull request(s) merged: 1 by ghosts · 0 by people and their sessions", text)
        self.assertIn("Open problems:\n- [main is broken: a workflow's latest run failed]", text)
        self.assertLess(text.index("Merged:"), text.index("Open problems:"))
        self.assertIn("Nothing merged", week.render(week.compute({}, NOW, 7, BOT)))
        self.assertEqual([r["name"] for r in repo["releases"]], ["v1.0.67"], "a release from October is not this week's")
        self.assertIn("Released: [v1.0.67]", text)

    def test_every_merge_is_a_source_though_the_digest_shows_25(self):
        many = {"app": {"closed_in_last_14_days": [
            {"number": n, "title": f"Change {n}", "author": "nick", "url": f"{URL}pull/{n}", "closed_at": "2026-11-29T10:00:00Z", "merged_at": "2026-11-29T10:00:00Z"}
            for n in range(1, 41)]}}
        listed = week.compute(many, NOW, 7, BOT)
        self.assertEqual(len(listed["repos"][0]["merged"]), 40)
        text = week.render(listed)
        self.assertIn("- and 15 more", text)
        self.assertNotIn("pull/40)", text)

    def test_ghost_work_is_counted_by_the_engines_records_not_by_the_author(self):
        """A merge counts as the ghosts' when the Runs ledger has a work run for
        the issue its head branch names, whoever the author shows as; a
        builder's pull request from a person's session does not."""
        from agentlib import markers
        runs = [{"kind": "start", "repo": "mehshell", "issue": 7}, {"kind": "handover", "repo": "mehshell", "issue": 8}, {"kind": "stale", "repo": "app", "issue": 3}]
        ref = lambda n: f"agent/issue-{n}"  # noqa: E731
        self.assertTrue(markers.issue_from_branch(ref(7)) == 7, "the work runs' branch shape")
        pulls = {"mehshell": [{"number": 9, "merged_at": "2026-11-29T10:00:00Z", "head": {"ref": ref(7)}, "user": {"login": "jordan-owner"}},
                              {"number": 10, "merged_at": "2026-11-29T11:00:00Z", "head": {"ref": ref(8)}},
                              {"number": 11, "merged_at": "2026-11-29T11:00:00Z", "head": {"ref": "claude/session-fix"}},
                              {"number": 12, "merged_at": None, "head": {"ref": ref(7)}}],
                 "app": [{"number": 4, "merged_at": "2026-11-29T11:00:00Z", "head": {"ref": ref(3)}}]}
        self.assertEqual(week.ghost_work(runs, pulls, markers.issue_from_branch), {("mehshell", 9), ("mehshell", 10)})

    def test_the_key(self):
        text = "---\nname: Recap\nwhen: fri 16:00\ntools: [github-read]\nwindow_days: 7\n---\nThe week, in short, from the lists.\n"
        self.assertEqual(schedules.parse("recap", text).window_days, 7)
        for bad in ("window_days: 0.5", "window_days: 15", "window_days: true"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                schedules.parse("x", text.replace("window_days: 7", bad))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", text.replace("[github-read]", "[web]"))
        for job in ("weekly-recap", "agent-summary"):
            path = os.path.join(os.path.dirname(HERE), "schedules", f"{job}.md")
            if os.path.exists(path) and "window_days:" in open(path, encoding="utf-8").read():
                loaded = schedules.load_one(os.path.dirname(path), job)
                self.assertTrue(loaded.window_days and loaded.citations, job)

    def test_the_file_job_renders_the_lists_and_cites_only_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = os.path.join(tmp, "area", "data")
            os.makedirs(area)
            with open(os.path.join(area, week.FILE), "w") as handle:
                json.dump(week.compute(REPOS, NOW, 7, BOT), handle)
            with open(os.path.join(area, "app.json"), "w") as handle:
                json.dump(REPOS["app"], handle)
            os.makedirs(os.path.join(tmp, "doctor-tar"))
            tar = os.path.join(tmp, "doctor-tar", "schedule-in.tar")
            handoff.pack(os.path.join(tmp, "area"), tar)
            env = {"RUNNER_TEMP": tmp, "IN_SHA256": handoff.sha256(tar), "TRACKER_SNAPSHOT": ""}
            summary = ("- The board now prices drafted jobs on plan tokens. [src: https://github.com/acme/app/pull/212]\n"
                       "- v0.1.6-rc1 shipped. [src: https://github.com/acme/app/pull/178]")
            with mock.patch.dict(os.environ, env):
                cited, _notes = schedule.cite(own_business(), summary, [], (), schedule.WINDOW_SOURCES)
                digest, notes = schedule.week_lists(cited, [])
        current = next(line for line in digest.splitlines() if "plan tokens" in line and "[src:" in line)
        old = next(line for line in digest.splitlines() if "v0.1.6-rc1" in line)
        self.assertFalse(current.lstrip("- ").startswith("Unverified"), current)
        self.assertIn("Unverified", old, "an October item outside the window is no source")
        self.assertIn("1 of 2 claim line(s)", digest)
        self.assertIn("## The window (2026-11-23 to 2026-11-30, listed from the snapshot)", digest)
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
