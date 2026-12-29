"""The shift doctor's `red_at_github` check: a repository that lives on the lab forge is still built, published and released at
GitHub, from the copy. A workflow that fails there, or doesn't start for what landed, is a ticket that starts a ghost by itself.
Made-up fixtures only."""
import copy
import os
import sys
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github  # noqa: E402
import test_doctor_files_to_tracker as filing  # noqa: E402
from agentlib import copyruns, doctor, doctorclose, groom, publicguard, schedules  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from test_doctor_by_home import NOW, Hub, There, by_home, collector  # noqa: E402

DOCS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "shift-doctor.md")
OLD, NEW = "a" * 40, "b" * 40
CI, IMAGE, ISO, RELEASE, WATCH = (f".github/workflows/{name}.yml" for name in ("ci", "image", "iso", "release", "after-image"))
FILES = {
    CI: "on:\n  push:\n    branches: [main]\n",
    IMAGE: "on:\n  push:\n    branches: [main]\n    paths:\n      - 'images/app/**'\n      - '!images/app/*.md'\n",
    ISO: "on:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '0 5 * * 1'\n",
    RELEASE: "on:\n  workflow_dispatch:\n",
    WATCH: "on:\n  workflow_run:\n    workflows: [image]\n",
}
NUMBER = {path: 100 + place for place, path in enumerate(FILES)}


def at(hours):
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ran(number, path, conclusion, hours, event="push", who="person", sha=NEW):
    return {"id": number, "workflow_id": NUMBER[path], "path": path, "name": os.path.basename(path), "event": event, "conclusion": conclusion,
            "status": "completed" if conclusion else "in_progress", "head_branch": "main", "head_sha": sha, "created_at": at(hours), "updated_at": at(hours - 0.1),
            "html_url": f"https://github.com/acme/app/actions/runs/{number}", "triggering_actor": {"login": who}}


def failed(number=1, name="build", **more):
    return {"id": number, "name": name, "conclusion": "failure", "steps": [{"name": "Build"}], "runner_name": "GitHub Actions 7", **more}


class Copy:
    """GitHub's side: its runs, asked for with the filters the reader uses, and what it says of jobs, commits and issues."""

    def __init__(self, *runs, jobs=None, notes=None, files=(), issues=(), off=(), landed=NEW, status="ahead", change=None):
        self.runs, self.jobs, self.notes, self.asked = sorted(runs, key=lambda r: r["created_at"], reverse=True), jobs or {}, notes or {}, []
        self.files, self.issues, self.off, self.landed, self.status = files, list(issues), off, landed, status
        self.change = change

    def __call__(self, address, **asked):
        self.asked.append((address, asked))
        if address == "actions/workflows":
            return {"workflows": [{"id": NUMBER[path], "path": path, "name": os.path.basename(path), "state": "disabled_manually" if path in self.off else "active"} for path in FILES]}
        if address.endswith("/runs"):
            parts, found = address.split("/"), self.runs
            assert asked["branch"] == "main"
            if len(parts) == 4:
                found = [r for r in found if r["workflow_id"] == int(parts[2])]
            found = [r for r in found if asked.get("status") in (None, r["conclusion"]) and asked.get("event") in (None, r["event"])
                     and r["created_at"] >= asked.get("created", ">=")[2:]]
            first = asked["per_page"] * (asked.get("page", 1) - 1)
            return {"workflow_runs": copy.deepcopy(found[first:first + asked["per_page"]])}
        if address.endswith("/jobs"):
            return {"jobs": self.jobs.get(int(address.split("/")[2]), [failed()])}
        if address.endswith("/annotations"):
            return [{"message": text} for text in self.notes.get(int(address.split("/")[1]), ["Process completed with exit code 1."])]
        if address == "commits" and "path" in asked:
            return [{"sha": "c" * 40}] if self.change else []
        if address == "commits/" + "c" * 40:
            return {"files": [{"filename": self.change}]}
        if address == "commits":
            return [{"sha": self.landed}] if self.landed else []
        if address.startswith("compare/"):
            return {"status": self.status, "files": [{"filename": name} for name in self.files], "commits": [{"commit": {"committer": {"date": at(3)}}}]}
        if address == "issues":
            return self.issues
        raise AssertionError(address)

    def look(self, files=None):
        return copyruns.look(self, "main", (files or FILES).get, NOW)


def kinds(found):
    return {item["workflow"]: item["kind"] for item in found}


class Red(unittest.TestCase):
    def test_the_newest_result_decides(self):
        (one,) = Copy(ran(1, CI, "success", 9), ran(2, CI, "failure", 5), ran(3, CI, "timed_out", 2)).look()
        self.assertEqual((one["kind"], one["workflow"], one["url"][-1], one["runs"], one["since"], one["passed"], one["failed"]),
                         ("red", CI, "3", 2, at(4.9), at(9), ["build"]))
        self.assertEqual(Copy(ran(1, CI, "failure", 5), ran(2, CI, "success", 2)).look(), [])

    def test_a_run_that_says_nothing_hides_no_failure(self):
        for nothing in ("skipped", "cancelled", "neutral", None):
            self.assertEqual(kinds(Copy(ran(1, CI, "failure", 5), ran(2, CI, nothing, 2)).look()), {CI: "red"}, nothing)

    def test_a_push_ends_a_scheduled_failure_only_when_it_ran_what_failed(self):
        failure = ran(1, ISO, "failure", 90, "schedule")
        for name, conclusion, stands in (("build 2/2", "success", False), ("build 1/2", "skipped", True), ("other", "success", True)):
            found = Copy(failure, ran(2, ISO, "success", 1), jobs={1: [failed(name="build 1/2")], 2: [failed(name=name, conclusion=conclusion)]}).look()
            self.assertEqual([(item["kind"], item["timed"], item["pushes"]) for item in found], [("red", True, 1)] if stands else [], name)
        for event in ("schedule", "workflow_dispatch"):
            self.assertEqual(Copy(failure, ran(2, ISO, "success", 1, event)).look(), [])

    def test_what_fails_only_on_the_schedule_is_no_pushs_to_repair(self):
        passed = [failed(conclusion="success")]
        (one,) = Copy(ran(1, ISO, "failure", 90, "schedule"), ran(2, ISO, "success", 60), ran(3, ISO, "failure", 40, "schedule"), ran(4, ISO, "success", 1), jobs={2: passed, 4: passed}).look()
        self.assertEqual((one["timed"], one["runs"], one["pushes"]), (True, 2, 1))

    def test_a_push_whose_jobs_can_t_be_read_is_an_error_and_one_with_a_refused_file_ran_nothing(self):
        failure = ran(1, ISO, "failure", 90, "schedule")
        with self.assertRaises(ValueError):
            Copy(failure, ran(2, ISO, "success", 1), jobs={2: []}).look()
        self.assertEqual({(item["timed"], item["pushes"]) for item in Copy(failure, ran(2, ISO, "startup_failure", 1), jobs={2: []}).look()}, {(False, 0), (True, 0)})

    def test_one_fault_on_both_lines_is_told_once_by_the_older(self):
        night, push = ran(1, ISO, "failure", 50, "schedule"), ran(2, ISO, "failure", 5)
        self.assertEqual([item["timed"] for item in Copy(night, push).look()], [True])
        self.assertEqual([item["timed"] for item in Copy(night, ran(0, ISO, "failure", 60)).look()], [False])
        self.assertEqual([item["timed"] for item in Copy(night, push, jobs={2: [failed(name="other")]}).look()], [False, True], "two faults")

    def test_a_dead_machines_newer_run_still_stands_when_the_older_failure_is_repaired(self):
        found = Copy(ran(1, ISO, "failure", 50, "schedule"), ran(2, ISO, "success", 40), ran(3, ISO, "failure", 5, "schedule"),
                     jobs={2: [failed(conclusion="success")], 3: [failed(3, "upload")]}, notes={3: ["The hosted runner lost communication with the server."]}).look()
        self.assertEqual([(item["kind"], item["url"][-1]) for item in found], [("github", "3")])

    def test_a_scheduled_pass_ends_no_pushs_failure(self):
        self.assertEqual([item["timed"] for item in Copy(ran(1, ISO, "failure", 50), ran(2, ISO, "success", 5, "schedule")).look()], [False])

    def test_a_pass_that_the_newest_hundred_leave_out_is_asked_for(self):
        others = [ran(1000 + n, CI, "success", 1) for n in range(120)]
        self.assertEqual(Copy(ran(1, ISO, "failure", 90, "schedule"), ran(2, ISO, "success", 50, "schedule"), *others).look(), [])
        self.assertEqual(kinds(Copy(ran(2, ISO, "failure", 50, "schedule"), ran(1, ISO, "success", 90, "schedule"), *others).look()), {ISO: "red"})

    def test_which_starts_count(self):
        self.assertEqual(kinds(Copy(ran(1, RELEASE, "failure", 3, "workflow_dispatch", "github-actions[bot]")).look()), {RELEASE: "red"}, "a release step of ours")
        self.assertEqual(Copy(ran(1, RELEASE, "failure", 3, "workflow_dispatch")).look(), [], "whoever started it reads it")
        self.assertEqual(kinds(Copy(ran(1, WATCH, "failure", 3, "workflow_run")).look()), {WATCH: "red"})
        self.assertEqual(Copy(ran(1, CI, "failure", 3, "schedule")).look(), [], "a clock it no longer has can make nothing good")

    def test_a_workflow_that_is_off_or_gone_is_not_asked_to_pass(self):
        run = ran(1, CI, "failure", 3)
        self.assertEqual(Copy(run, off=(CI,)).look(), [])
        self.assertEqual(Copy(run).look({ISO: FILES[ISO]}), [])
        self.assertEqual(Copy(ran(1, CI, "failure", 24 * 40)).look(), [], "older than any clock's next turn")

    def test_githubs_own_fault_is_none_of_ours(self):
        lost, billing = "The self-hosted runner lost communication with the server.", "The job was not started because recent account payments have failed"
        run = ran(9, CI, "failure", 2)
        for text in (lost, billing, "The runner has received a shutdown signal. This can happen when", "The job was not acquired by Runner of type hosted even after multiple attempts"):
            self.assertEqual(kinds(Copy(run, notes={1: [text]}).look()), {CI: "github"}, text)
        self.assertEqual(kinds(Copy(run, jobs={9: [failed(steps=[], runner_name="")]}, notes={1: []}).look()), {CI: "github"}, "no machine ever took it")
        refused = {"jobs": {9: [failed(steps=[], runner_name="")]}, "notes": {1: ["Branch main is not allowed to deploy to pages due to environment protection rules."]}}
        self.assertEqual(kinds(Copy(run, **refused).look()), {CI: "red"}, "a rule of ours refused it")
        both = {"jobs": {9: [failed(1), failed(2, "tests")]}, "notes": {1: [lost]}}
        self.assertEqual(Copy(run, **both).look()[0]["failed"], ["build", "tests"], "one job of ours is enough")
        self.assertEqual(kinds(Copy(run, jobs={9: []}).look()), {CI: "red"}, "GitHub refused the file")

    def test_a_lost_machine_hides_no_older_failure_of_ours(self):
        (one,) = Copy(ran(8, CI, "failure", 5), ran(9, CI, "failure", 2), jobs={9: [failed(3)]}, notes={3: ["The hosted runner lost communication with the server."]}).look()
        self.assertEqual((one["kind"], one["url"][-1], one["runs"]), ("red", "8", 2))

    def test_the_issue_the_repository_keeps_is_named_for_the_same_run_alone(self):
        for number, named in ((9, {"number": 77, "url": "https://x/77"}), (8, None)):
            issue = {"number": 77, "html_url": "https://x/77", "body": f"- **ci**: failed ([run](https://github.com/acme/app/actions/runs/{number})); last passed: never"}
            (one,) = Copy(ran(9, CI, "failure", 2), issues=[issue]).look()
            self.assertEqual(one.get("issue"), named)
        green = Copy(ran(9, CI, "success", 2))
        green.look()
        self.assertNotIn("issues", [address for address, _ in green.asked])


class Unstarted(unittest.TestCase):
    before = ran(1, IMAGE, "success", 30, sha=OLD)

    def test_a_publish_that_did_not_start_for_what_landed(self):
        (one,) = Copy(self.before, files=["docs/a.md", "images/app/Dockerfile"]).look()
        self.assertEqual((one["kind"], one["workflow"], one["sha"], one["last_sha"], one["file"], one["since"]), ("unstarted", IMAGE, NEW, OLD, "images/app/Dockerfile", at(3)))

    def test_what_it_does_not_have_to_start_for(self):
        self.assertEqual(Copy(self.before, files=["docs/a.md", "images/app/README.md"]).look(), [], "its own paths decide, the last one that matches")
        self.assertEqual(Copy(ran(1, IMAGE, "success", 30, sha=NEW), files=["images/app/Dockerfile"]).look(), [])
        self.assertEqual(Copy(self.before, files=["images/app/Dockerfile"], status="behind").look(), [], "its run is for a later commit")
        self.assertEqual(Copy(self.before, files=["images/app/Dockerfile"], landed="").look(), [], "nothing has been there for an hour")
        self.assertEqual(Copy(ran(1, CI, "success", 30, sha=OLD), files=["src/a.py"]).look(), [], "it publishes nothing")
        self.assertEqual(Copy(files=["images/app/Dockerfile"]).look(), [], "never ran: nothing to count from")
        self.assertEqual(Copy(self.before, files=["images/app/Dockerfile"], off=(IMAGE,)).look(), [])

    def test_a_run_under_way_has_started_and_a_cancelled_one_has_not(self):
        for conclusion, told in ((None, {}), ("skipped", {}), ("cancelled", {IMAGE: "unstarted"})):
            self.assertEqual(kinds(Copy(self.before, ran(2, IMAGE, conclusion, 2), files=["images/app/Dockerfile"]).look()), told, conclusion)

    def test_the_time_a_landing_gets(self):
        gh = Copy(self.before, files=["images/app/Dockerfile"])
        gh.look()
        self.assertEqual([asked["until"] for address, asked in gh.asked if address == "commits"], [at(1)])

    def test_when_more_files_changed_than_github_names_the_paths_are_asked_for(self):
        many = [f"docs/{n}.md" for n in range(300)]
        for change, told in (("images/app/Dockerfile", {IMAGE: "unstarted"}), ("images/app/README.md", {}), (None, {})):
            gh = Copy(self.before, files=many, change=change)
            self.assertEqual(kinds(gh.look()), told, change)
            self.assertIn(("commits", {"sha": NEW, "path": "images/app", "since": at(30), "per_page": 1}), gh.asked)

    def test_paths_ignore(self):
        push = {"paths-ignore": ["docs/**"]}
        self.assertEqual([copyruns.touches(push, files) for files in (["docs/a.md"], ["docs/a.md", "x"])], [False, True])


class Collected(unittest.TestCase):
    def one(self, *names, left=None, **where):
        there = There(file_text=lambda path, ref=None: (FILES.get(path), NEW))
        hub = left or Hub({f"repos/acme/{name}/actions/{what}": answer for name in names for what, answer in (
            ("runs", {"workflow_runs": [ran(9, CI, "failure", 2)]}), ("workflows", Copy()("actions/workflows")), ("runs/9/jobs", {"jobs": [failed()]}), (f"workflows/{NUMBER[CI]}/runs", {}))}
            | {f"repos/acme/{name}/{what}": [] for name in names for what in ("check-runs/1/annotations", "issues", "commits")})
        return collector(by_home(Hub(moved=tuple(n for n, home in where.items() if home == "forge")), there, **where), *names, left=hub), hub

    def test_only_a_repository_that_moved_and_its_files_where_it_lives(self):
        one, hub = self.one("app", "site", app="forge", site="github", agents="github")
        (item,) = one.red_at_github()
        self.assertEqual((item["repo"], item["branch"], item["workflow"], one.problems), ("app", "main", CI, []))
        self.assertFalse([path for path, _ in hub.asked if "/site/" in path or "/contents/" in path])

    def test_a_ticket_from_before_the_move_closes_once_its_workflow_passes_there(self):
        one, _ = self.one("app", app="forge", agents="github")
        one.red_at_github()
        self.assertEqual(sorted(one.default_green), sorted(doctor.red_key("app", path, timed) for path in FILES for timed in (False, True) if (path, timed) != (CI, False)), "what is red there is not said to pass")

    def test_while_nothing_moved_github_is_not_asked(self):
        hub = Hub()
        self.assertEqual((collector(hub, "app").red_at_github(), hub.asked), ([], []))

    def test_github_away_is_said_once_and_nothing_is_red(self):
        class Away(Hub):
            def get(self, path, **params):
                self.asked.append(path)
                raise self.error
        for error in (GitHubError(503, "GET", "x", "away"), GitHubError(403, "GET", "x", "rate limit"), OSError("no route")):
            away = Away()
            away.error = error
            one, _ = self.one("app", "site", left=away, app="forge", site="forge", agents="github")
            self.assertEqual((one.red_at_github(), len(away.asked), len(one.problems), one.unread_checks), ([], 1, 1, {"red_at_github"}), error)
            self.assertIn("nothing red is looked for", one.problems[0])

    def test_one_repository_that_can_t_be_read_hides_no_other(self):
        one, hub = self.one("app", "site", app="forge", site="forge", agents="github")
        del hub.answers["repos/acme/app/actions/runs"]
        self.assertEqual([item["repo"] for item in one.red_at_github()], ["site"])
        self.assertEqual((len(one.problems), one.unread_checks), (1, {"red_at_github"}))

    def test_a_forge_that_gives_no_file_is_not_a_green_copy(self):
        one, _ = self.one("app", app="forge", agents="github")
        one.gh = by_home(Hub(), There(file_text=ForgeError(502, "x", "away")), app="forge", agents="github")
        self.assertEqual((one.red_at_github(), len(one.problems), one.unread_checks), ([], 1, {"red_at_github"}))

    def test_the_control_repositorys_runs_at_github_are_told_once(self):
        """Its code moves before its engine: the runs at GitHub are in the window's list too, for the checks of the engine."""
        red = [ran(9, IMAGE, "failure", 5), ran(10, CI, "failure", 5)]
        for home, told in (("forge", []), ("github", ["agents"])):
            hub = Hub({"repos/acme/agents/actions/runs": {"workflow_runs": red}, "repos/acme/agents/actions/workflows": {"workflows": []}})
            one = collector(by_home(hub, There(runs_list=([], True)), agents=home), "agents", left=hub)
            one.engine = hub
            one.run_jobs = lambda *_: [failed()]
            self.assertEqual(([item["repo"] for item in one.unpublished()], sorted({item["repo"] for item in one.red_default()})), (told, told), home)


def told(**more):
    return {"red_at_github": [{"repo": "app", "branch": "main", "kind": "red", "workflow": IMAGE, "name": "image", "event": "push", "conclusion": "failure", "sha": NEW, "at": at(3),
                               "url": "https://github.com/acme/app/actions/runs/9", "runs": 2, "since": at(4), "passed": at(30), "failed": ["build"], "run_id": 9, "failed_at": at(3), **more}],
            "taken_at": doctor.iso(NOW), "control_repo": "agents"}


ISSUE = {"number": 77, "url": "https://github.com/acme/app/issues/77"}


class Check(unittest.TestCase):
    def test_one_ticket_a_workflow_where_the_repository_lives_that_starts_by_itself(self):
        (one,) = doctor.check_red_at_github(told(issue=ISSUE))
        self.assertEqual((one.key, one.action, one.repo, one.file_in, one.severity, one.newer), (f"red_at_github:app:{IMAGE}", "pr", "agents", "app", "block", at(3)))
        for words in ("actions/runs/9", "2 runs, the newest after a push", "Failed: build", "[app#77](https://github.com/acme/app/issues/77)", "closes itself", "Never commit to the copy", "## Done when"):
            self.assertIn(words, one.ticket_body)
        self.assertNotIn("closes itself", doctor.check_red_at_github(told())[0].ticket_body)
        (nightly,) = doctor.check_red_at_github(told(event="schedule", timed=True, pushes=30))
        self.assertEqual((nightly.key, nightly.facts["timed"]), (f"red_at_github:app:{IMAGE}:schedule", True))
        for words in ("has failed on its schedule since", "30 push(es) passed since and are no repair", "or a push that ran what failed"):
            self.assertIn(words, nightly.ticket_body)
        self.assertIn("fails at GitHub on its schedule", nightly.ticket_title)
        self.assertIn("refused the workflow's file", doctor.check_red_at_github(told(failed=[]))[0].ticket_body)

    def test_a_failure_of_the_last_two_hours_waits(self):
        self.assertEqual([len(doctor.check_red_at_github(told(since=at(hours)))) for hours in (1.9, 2.1)], [0, 1])

    def test_a_publish_that_died_with_its_machine_is_a_ticket_after_five_hours(self):
        for workflow, name, hours, action in ((IMAGE, "image", 4.9, "none"), (IMAGE, "image", 5.1, "pr"), (RELEASE, "release", 5.1, "pr"), (CI, "ci", 5.1, "none"), (CI, "ci", 48.1, "pr")):
            (one,) = doctor.check_red_at_github(told(kind="github", workflow=workflow, name=name, since=at(hours)))
            self.assertEqual((one.key, one.action), (f"red_at_github:app:{workflow}:again", action), (name, hours))
            if action == "pr":
                self.assertIn("Start it again; nothing here is at fault.", one.ticket_body)
                self.assertEqual(one.newer, "", "nothing has to run first for it to come back")

    def test_a_publish_that_did_not_start(self):
        (one,) = doctor.check_red_at_github(told(kind="unstarted", last_sha=OLD, file="images/app/Dockerfile", since=at(1.1)))
        self.assertEqual((one.key, one.action), (f"red_at_github:app:{IMAGE}:unstarted", "pr"))
        for words in (NEW[:12], OLD[:12], "images/app/Dockerfile", "a later commit"):
            self.assertIn(words, one.ticket_body)

    def test_what_a_public_repository_and_a_ghost_may_be_given(self):
        for kind in ("red", "unstarted", "github"):
            (one,) = doctor.check_red_at_github(told(kind=kind, name=IMAGE, since=at(9), last_sha=OLD, file="images/app/Dockerfile", issue=ISSUE))
            self.assertTrue(doctor.public_safe(one))
            self.assertEqual(publicguard.find(fake_github.cfg(), one.ticket_title, one.ticket_body, private_repos=("agents", "lab-infra")), "")
            self.assertFalse(groom.private_marks(f"{one.ticket_title}\n{one.ticket_body}"))
            self.assertEqual(doctorclose.ci_workflow_file(one.ticket_body), "", "a ticket that names the file is a builder's, not a ghost's")
            self.assertLessEqual(len(one.ticket_title), 120)

    def test_it_is_listed_wherever_checks_are(self):
        with open(DOCS, encoding="utf-8") as handle:
            self.assertIn("| `red_at_github` |", handle.read())
        for names in (dict(doctor.CHECKS), schedules.DOCTOR_CHECKS, doctor.CONTROL_REPO_CHECKS, doctor.PUBLIC_SAFE, doctor.STARTS_IN_CONTROL, doctor.STARTS_IN_PUBLIC):
            self.assertIn("red_at_github", names)
        self.assertNotIn("red_at_github", doctor.checks_that_ran({"taken_at": at(0)}, None, []), "not read is no answer")
        self.assertEqual(doctor.check_red_at_github({"taken_at": at(0)}), [])


class ToAGhost(filing.ItsFindingsGoToTheTracker):
    """Through the step that files: `plan_doctor`."""

    # The tests of the class this one borrows its set-up from run in their own file.
    locals().update({name: None for name in dir(filing.ItsFindingsGoToTheTracker) if name.startswith("test_")})

    def test_it_is_queued_for_a_ghost_in_the_repository_the_control_one_included(self):
        for repo, public in (("app", True), ("northwind-control", False)):
            github = {**told(repo=repo), "checks": ["red_at_github"], "control_repo": "northwind-control"}
            (item,) = self.plan(filing.job(), github=github, taken_at=doctor.iso(NOW),
                                repos=[{"name": "app", "private": False, "visibility": "public", "owner": {"login": "northwind"}}])["tracker"]
            self.assertEqual([label for label in item["entry"]["labels"] if not label.startswith("suggested:")], ["queued", "board:todo", f"repo:{repo}"], public)


if __name__ == "__main__":
    unittest.main()
