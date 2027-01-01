"""The shift doctor's `release_stalled` check: a repository that releases on a schedule (it keeps an open
issue labelled `release-schedule`, as bromigOS's and ghost's release-schedule.yml do) with no release for
three weekdays while merges wait gets a ticket that says why, from the schedule's own words, and the fix
for that reason (2026-12-21: bromigOS went seven days with no release while changes waited to publish)."""

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

import fake_github  # noqa: F401 (puts scripts/ on the path)
import doctor as collector
from agentlib import doctor, schedules

MONDAY = datetime(2026, 12, 21, 23, 0, tzinfo=timezone.utc)  # Monday, 15:00 in Los Angeles


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def item(published="2026-12-14T21:00:00Z", waiting=20, status="No candidate, Monday: nothing has merged.", ran=None, state="active", pulls=()):
    return {"repo": "bromigOS", "tag": "v0.1.10-rc1", "published_at": published, "prerelease": True, "waiting": waiting, "status": status,
            "status_url": "https://github.com/example/bromigOS/issues/9", "workflow_state": state, "last_run_at": ran or iso(MONDAY),
            "last_run_url": "https://example.invalid/run/2", "release_pulls": list(pulls)}


def found(*items, now=MONDAY):
    return doctor.check_release_stalled({"taken_at": iso(now), "release_schedule": list(items)})


class Check(unittest.TestCase):
    def test_three_weekdays_with_merges_waiting_is_a_ticket(self):
        (one,) = found(item(status="No candidate, Monday 21 December, 07:00 PST: main isn't green, and no release is cut from a red main: "
                                   "bromigos-org/bromigOS: mcp standalone: failure (https://example.invalid/run/1). (the run)"))
        self.assertEqual((one.check, one.action, one.repo), ("release_stalled", "ticket", "bromigOS"))
        self.assertEqual(one.title, "bromigOS: no release for 5 weekdays while 20 merges wait")
        self.assertEqual(one.facts, {"repo": "bromigOS", "tag": "v0.1.10-rc1"})
        self.assertIn("mcp standalone: failure", one.ticket_body)
        self.assertIn("Fix the red workflow", one.ticket_body)
        self.assertIn("## Done when", one.ticket_body)

    def test_not_yet_or_nothing_waiting(self):
        self.assertEqual(found(item(published="2026-12-17T21:00:00Z")), [], "Friday, Monday: two weekdays")
        self.assertEqual(found(item(waiting=0)), [])
        self.assertEqual(len(found(item(published="2026-12-16T21:00:00Z"))), 1, "Thursday, Friday, Monday: three")

    def test_weekends_do_not_count(self):
        self.assertEqual(doctor.weekdays_between(datetime(2026, 12, 18, 20, tzinfo=timezone.utc), MONDAY), 1)
        self.assertEqual(doctor.weekdays_between(datetime(2026, 12, 14, 20, tzinfo=timezone.utc), MONDAY), 5)

    def test_the_fix_follows_the_reason(self):
        pull = {"number": 730, "title": "release: v0.1.10-rc2", "url": "https://github.com/example/bromigOS/pull/730",
                "created_at": "2026-12-18T15:10:00Z", "queued": False}
        cases = [
            (item(pulls=[pull]), "Queue the release pull request"),
            (item(pulls=[{**pull, "queued": True}]), "queued but hasn't landed"),
            (item(status="No candidate: the secret RELEASE_TOKEN is missing"), "RELEASE_TOKEN is missing or refused"),
            (item(status="No candidate: holding v0.1.10-rc2 for Friday's stable run"), "holds a candidate"),
            (item(ran="2026-12-16T15:00:00Z"), "GitHub turns a schedule off"),
            (item(state="disabled_inactivity"), "GitHub turns a schedule off"),
            ({**item(ran="2026-12-16T15:00:00Z"), "status_updated": iso(MONDAY)}, "GitHub turns a schedule off"),
            ({**item(status="No candidate: main isn't green"), "last_run_at": None, "runs_read": False}, "Fix the red workflow"),
            (item(status=""), "Read the schedule's latest run"),
        ]
        for case, words in cases:
            (one,) = found(case)
            self.assertIn(words, one.ticket_body, words)
        (one,) = found(item(pulls=[pull]))
        self.assertTrue(any("#730" in line and "not in the merge queue" in line for line in one.evidence))

    def test_one_ticket_per_stuck_release_whatever_it_says(self):
        (a,) = found(item(waiting=20, status="No candidate: main isn't green"))
        (b,) = found(item(waiting=31, status="No candidate: the release PR #730 is still open"), now=MONDAY.replace(day=22))
        self.assertEqual(a.fingerprint, b.fingerprint, "the facts are the repository and the release")

    def test_status_text_from_the_issue(self):
        body = ("The release schedule keeps this issue up to date.\n\n## Next release candidate\n\n<!-- rc -->\n**No candidate**, Monday: "
                "the release PR #730 is still open. ([the run](https://example.invalid/r))\n<!-- /rc -->\n\n<!-- stable -->\nNot run yet.\n<!-- /stable -->\n")
        self.assertEqual(doctor.release_status_text(body), "No candidate, Monday: the release PR #730 is still open. (the run)")
        self.assertEqual(doctor.release_status_text("<!-- release -->\n**Releasing**, Tuesday: 2 merged.\n<!-- /release -->"), "Releasing, Tuesday: 2 merged.")
        self.assertEqual(doctor.release_status_text("no markers"), "")

    def test_release_commits_and_branches(self):
        for subject in ("release: v0.1.10-rc1 (#720)", "ghost 0.1.23 (#152)", "release: v0.2.0"):
            self.assertTrue(doctor.RELEASE_COMMIT.match(subject), subject)
        self.assertFalse(doctor.RELEASE_COMMIT.match("ghost login reaches a store (#151)"))
        for ref in ("release/v0.1.10-rc1", "release-0.1.24", "release/v0.2.0"):
            self.assertTrue(doctor.RELEASE_BRANCH.match(ref), ref)
        self.assertFalse(doctor.RELEASE_BRANCH.match("release-dryrun/v0.1.10-rc2"))

    def test_it_is_listed_wherever_checks_are(self):
        self.assertIn("release_stalled", dict(doctor.CHECKS))
        self.assertIn("release_stalled", schedules.DOCTOR_CHECKS)


class Collected(unittest.TestCase):
    def test_only_repositories_with_the_status_issue(self):
        calls = []

        def get(path, **query):
            calls.append((path, query))
            if path.endswith("/issues"):
                return [{"body": "<!-- rc -->\nfrom a pull request\n<!-- /rc -->", "pull_request": {}},
                        {"body": "<!-- rc -->\n**No candidate**, Monday: nothing has merged.\n<!-- /rc -->", "html_url": "https://github.com/example/bromigOS/issues/9",
                         "updated_at": "2026-12-21T15:00:00Z"}] if "/bromigOS/" in path else []
            if "/compare/" in path:
                if query.get("page", 1) > 1:
                    raise AssertionError("a short page is the last")
                return {"ahead_by": 5, "commits": [{"commit": {"message": "hw: detect GPUs (#727)\n\nbody"}}, {"commit": {"message": "release: v0.1.10-rc1 (#720)"}},
                                                   {"commit": {"message": "Builders: signed calls (#725)"}}]}
            if path.endswith("/release-schedule.yml"):
                return {"state": "active"}
            if path.endswith("/release-schedule.yml/runs"):
                return {"workflow_runs": [{"created_at": "2026-12-21T15:00:00Z", "html_url": "https://example.invalid/run/3"}]}
            raise AssertionError(path)

        def pulls(name):
            return [{"number": 730, "title": "release: v0.1.10-rc2", "html_url": "u", "created_at": "2026-12-21T15:10:00Z", "head": {"ref": "release/v0.1.10-rc2"},
                     "labels": [{"name": "merge-queue"}]},
                    {"number": 731, "title": "dry", "html_url": "u", "created_at": "x", "head": {"ref": "release-dryrun/v0.1.10-rc2"}, "labels": [], "draft": True},
                    {"number": 727, "title": "hw", "html_url": "u", "created_at": "x", "head": {"ref": "hw-gpus"}, "labels": []}]

        snapshot = SimpleNamespace(on_forge=lambda _name: False, org="example", now=MONDAY, repos=[{"name": "bromigOS", "default_branch": "main"}, {"name": "vector", "default_branch": "main"}],
                                   gh=SimpleNamespace(get=get), attempt=lambda what, fetch, default=None: fetch(), open_pulls=pulls)
        releases = [{"repo": "bromigOS", "list": [{"tag": "v0.1.9", "prerelease": False, "published_at": "2026-12-07T00:00:00Z"},
                                                  {"tag": "v0.1.10-rc1", "prerelease": True, "published_at": "2026-12-14T22:41:00Z"}]},
                    {"repo": "vector", "list": [{"tag": "v0.1.10-rc1", "prerelease": True, "published_at": "2026-12-14T22:40:00Z"}]},
                    {"repo": "young", "list": [{"tag": "v2.0.0", "prerelease": False, "published_at": "2026-12-18T22:40:00Z"}]},
                    {"repo": "empty", "list": []}]
        cls = next(c for c in vars(collector).values() if isinstance(c, type) and "release_schedule" in vars(c))
        (row,) = cls.release_schedule(snapshot, releases)
        self.assertEqual((row["repo"], row["tag"], row["waiting"], row["status"]), ("bromigOS", "v0.1.10-rc1", 4, "No candidate, Monday: nothing has merged."),
                         "2 seen and 2 past the page; the pull request in the issue list is not the status issue")
        self.assertEqual((row["workflow_state"], row["last_run_at"]), ("active", "2026-12-21T15:00:00Z"))
        self.assertFalse([path for path, _ in calls if "/young/" in path], "a release younger than three weekdays costs no call")
        self.assertEqual([(p["number"], p["queued"]) for p in row["release_pulls"]], [(730, True)])
        self.assertIn(("repos/example/bromigOS/compare/v0.1.10-rc1...main", {"per_page": 100, "page": 1}), calls)
        self.assertEqual(sum(1 for path, _ in calls if "/vector/" in path), 1, "vector keeps no status issue: one call")


if __name__ == "__main__":
    unittest.main()
