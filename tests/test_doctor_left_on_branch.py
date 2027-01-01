"""The shift doctor's `left_on_branch` check: a workflow that may not write the default branch leaves its result on a branch
at GitHub, and somebody brings it in (projects.yml `left_on_branch`). One ticket while the two files differ, none for a branch
that is gone or could not be read, and the same once the repository lives on the lab forge. Made-up fixtures only."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import doctor as steps  # noqa: E402
import test_doctor_files_to_tracker as filing  # noqa: E402
from agentlib import doctor, projects, schedules  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from test_doctor_by_home import There, by_home, collector  # noqa: E402
from test_homes import ENTRY  # noqa: E402

BRANCH, FILE, FOLDER = "data/refresh", "share/lab/catalog.toml", "share/lab"
TIP, BEFORE = "a" * 40, "b" * 40
OLD, NEW, OTHER = "1" * 40, "2" * 40, "3" * 40


def listing(blob):
    return [{"name": "other.toml", "path": f"{FOLDER}/other.toml", "type": "file", "sha": "9" * 40}, {"name": "catalog.toml", "path": FILE, "type": "file", "sha": blob}]


class Hub:
    """GitHub's client: the branch, its commit's parent and the default branch, each with the file it holds."""

    def __init__(self, waiting=NEW, before=OLD, main=OLD, tip=TIP, parents=(BEFORE,), error=None):
        self.files = {TIP: waiting, BEFORE: before, "main": main}
        self.tip, self.parents, self.error, self.asked = tip, parents, error, []

    def branch_sha(self, org, repo, branch):
        self.asked.append(branch)
        if self.error:
            raise self.error
        return self.tip if (org, repo, branch) == ("acme", "app", BRANCH) else None

    def commit(self, _org, _repo, sha):
        return {"sha": sha, "parents": [{"sha": p} for p in self.parents], "commit": {"committer": {"date": "2026-12-28T09:20:00Z"}}}

    def get(self, path, ref=None):
        self.asked.append((path, ref))
        if path != f"repos/acme/app/contents/{FOLDER}":
            raise GitHubError(404, "GET", path, "Not Found")
        return listing(self.files[ref])

    def dir_list(self, *_asked):
        raise AssertionError("GitHub's folder, for a repository that lives on the forge")


def registry(home="github", more=f'    left_on_branch: ["{BRANCH}: {FILE}"]\n'):
    return projects.parse("projects:\n" + ENTRY.format("app", home) + more + ENTRY.format("site", "github"))


def read(one, **kwargs):
    with mock.patch.object(steps.projects, "load", lambda: registry(**kwargs)):
        return one.left_on_branch()


def at_github(**how):
    one = collector(Hub(**how), "app", "site")
    return one, read(one)


class Collected(unittest.TestCase):
    def test_a_file_that_differs_waits(self):
        one, (item,) = at_github()
        self.assertEqual((item["repo"], item["branch"], item["file"], item["content"], item["older"], item["made_at"]),
                         ("app", BRANCH, FILE, NEW, False, "2026-12-28T09:20:00Z"))
        self.assertEqual((one.problems, getattr(one, "unread_checks", set())), ([], set()))
        self.assertEqual([a for a in one.gh.asked if a == BRANCH], [BRANCH], "only the repository that says so is read")

    def test_the_same_file_or_no_branch_is_nothing(self):
        self.assertEqual(at_github(main=NEW)[1], [])
        self.assertEqual(at_github(tip=None)[1], [])

    def test_one_made_from_a_file_that_changed_since_is_older(self):
        self.assertTrue(at_github(main=OTHER)[1][0]["older"])

    def test_what_can_t_be_read_is_not_no_branch(self):
        for how in ({"error": GitHubError(403, "GET", "x", "rate limit")}, {"error": GitHubError(502, "GET", "x", "away")}, {"parents": (BEFORE, OLD)}, {"waiting": ""}):
            one, (item,) = at_github(**how)
            self.assertIs(item["unread"], True, how)
            self.assertEqual(one.unread_checks, {"left_on_branch"}, "its own silence, and no other check's")
            self.assertIn(f"{FILE} on {BRANCH}", one.problems[0])
        with mock.patch.object(steps.projects, "load", side_effect=projects.ProjectsError("line 3")):
            one = collector(Hub(), "app")
            self.assertEqual((one.left_on_branch(), one.unread_checks), ([], {"left_on_branch"}))

    def moved(self, main, **how):
        """The repository on the lab forge, its branch still at GitHub, whose own copy of the default branch must not be asked."""
        hub, there = Hub(**how), There(dir_list=lambda folder, ref=None: main if isinstance(main, Exception) else listing(main))
        hub.files.pop("main")
        one = collector(by_home(hub, there, app="forge", site="github", agents="github"), "app", "site", left=hub)
        return one, read(one, home="forge")

    def test_once_the_repository_lives_on_the_forge(self):
        one, (item,) = self.moved(OLD)
        self.assertEqual((item["content"], item["older"], one.problems), (NEW, False, []))
        self.assertEqual(item["remote"], "https://github.com/acme/app", "where the branch is")
        self.assertEqual(self.moved(NEW)[1], [], "landed there, whatever GitHub's copy says")
        one, (item,) = self.moved(ForgeError(502, "x", "away"))
        self.assertEqual((item["unread"], "left_on_branch" in one.unread_checks), (True, True))


def waits(**more):
    return {"left_on_branch": [{"repo": "app", "branch": BRANCH, "file": FILE, "content": NEW, "older": False, "made_at": "2026-12-28T09:20:00Z",
                                "remote": "https://github.com/acme/app", "url": f"https://github.com/acme/app/compare/main...{TIP}", **more}]}


class Check(unittest.TestCase):
    def test_a_ticket_says_what_to_take_and_when_it_is_done(self):
        (one,) = doctor.check_left_on_branch(waits())
        self.assertEqual((one.action, one.repo, one.lane), ("ticket", "app", "coordinator"))
        for words in (f"git fetch https://github.com/acme/app {BRANCH}\n", f"git checkout FETCH_HEAD -- {FILE}\n", "2026-12-28", "## Done when"):
            self.assertIn(words, one.ticket_body)
        self.assertIn("left_on_branch", doctor.PUBLIC_SAFE, "it says only what is public in the repository itself")

    def test_unread_or_older_is_said_and_asks_nobody(self):
        for how, words in (({"unread": True}, "could not be read"), ({"older": True}, "makes it again")):
            (one,) = doctor.check_left_on_branch(waits(**how))
            self.assertEqual((one.action, one.severity), ("none", "info"))
            self.assertIn(words, one.summary)
        self.assertEqual(doctor.check_left_on_branch({}), [])

    def test_it_is_listed_wherever_checks_are(self):
        self.assertIn("left_on_branch", dict(doctor.CHECKS))
        self.assertIn("left_on_branch", schedules.DOCTOR_CHECKS)


class OneTicket(filing.ItsFindingsGoToTheTracker):
    """Through the step that files: `plan_doctor`, hour after hour."""

    # The tests of the class this one borrows its set-up from run in their own file.
    test_each_finding_is_a_tracker_entry_and_no_github_issue = test_at_most_its_cap = None
    test_a_finding_already_open_in_the_tracker_is_not_filed_again = test_with_no_tracker_its_findings_stay_github_issues = None

    def hour(self, hour, state, github):
        return self.plan(filing.job(), state=state, github={"checks": ["left_on_branch"], **github}, taken_at=f"2026-12-28T{hour:02d}:20:00Z",
                         repos=[{"name": "app", "private": False, "visibility": "public", "owner": {"login": "northwind"}}])

    def test_one_ticket_while_it_waits_and_none_beside_it(self):
        first = self.hour(10, None, waits())
        (item,) = first["tracker"]
        ticket = f"tracker:{item['entry']['identity']}"
        state = first["state"]
        state["findings"][item["finding"]]["ticket"] = ticket
        same = self.hour(11, state, waits())
        self.assertEqual((same["tracker"], same["tracker_updates"]), ([], []))
        newer = self.hour(12, same["state"], waits(content=OTHER))
        self.assertEqual(newer["tracker"], [], "the next week's, while the first is still open: no second ticket")
        self.assertEqual([(u["key"], u["close"]) for u in newer["tracker_updates"]], [(item["entry"]["identity"], False)])
        self.assertIn("with new facts", newer["tracker_updates"][0]["text"])
        # Hours in which the branch can't be read close nothing, file nothing and lose no ticket.
        state = newer["state"]
        for hour in (13, 14, 15):
            unread = self.hour(hour, state, {**waits(unread=True), "unread_checks": ["left_on_branch"]})
            self.assertEqual((unread["tracker"], unread["tracker_updates"]), ([], []))
            self.assertIn("could not be read", str(unread["findings"]))
            state = unread["state"]
        back = self.hour(16, state, waits(content=OTHER))
        self.assertEqual(back["tracker"], [], "read again: still the same ticket")
        state, closed = back["state"], []
        for hour in (17, 18, 19, 20):
            landed = self.hour(hour, state, {"left_on_branch": []})
            state, closed = landed["state"], closed + [u["key"] for u in landed["tracker_updates"] if u["close"]]
        self.assertIn(item["entry"]["identity"], closed, "the same file on both sides: it closes itself")


class Setting(unittest.TestCase):
    def test_it_is_read_strictly(self):
        self.assertEqual(registry().get("app").left_on_branch, ((BRANCH, FILE),))
        self.assertEqual(registry(more="").get("app").left_on_branch, ())
        for bad in ('["data/refresh"]', '["data/refresh: top.toml"]', '["data/refresh: ../x/y"]', '["da ta: share/x"]', '["a: b/c", "a: b/c"]', '["data/*: share/x"]'):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                registry(more=f"    left_on_branch: {bad}\n")


if __name__ == "__main__":
    unittest.main()
