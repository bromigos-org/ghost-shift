"""The shift doctor reads each repository where it lives (scripts/doctor.py on
agentlib/homeaddress.py): a moved one from the lab forge, the engine's own runs
from where they run, and what can't be read is said as not known, never fine."""
from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
import re
import sys
import unittest
import unittest.mock
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import doctor as steps  # noqa: E402
from agentlib import doctor, homeaddress, homes, paidbudget  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.github import GitHub, GitHubError  # noqa: E402
from test_forge_checks import FIXTURE, client  # noqa: E402
from test_forge_read import Recorded  # noqa: E402
from test_homes import registry  # noqa: E402

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
AT = "2026-12-26T08:00:00Z"
SHA = "a" * 40


class Hub(GitHub):
    """GitHub's client: what each address answers, and every address it was asked."""

    def __init__(self, answers=None, moved=()):
        self.answers, self.moved, self.asked, self.calls = answers or {}, moved, [], 0

    def get(self, path, **params):
        self.asked.append((path, params))
        for name in self.moved:
            if re.search(rf"/{name}(/|\Z)", path):
                raise AssertionError(f"GitHub was asked about a repository that moved: {path}")
        found = self.answers.get(path)
        if found is None:
            raise GitHubError(404, "GET", path, "Not Found")
        return found

    def request(self, method, path, params=None, body=None):
        assert method == "GET"
        return self.get(path, **(params or {}))

    def paginate(self, path, params=None, key=None, max_pages=50):
        found = self.get(path, **(params or {}))
        return found[key] if key else found


class There:
    """The lab forge's client: `more` are its answers, by name."""

    def __init__(self, **more):
        self.asked = []
        for name, answer in more.items():
            setattr(self, name, self._read(name, answer))

    def _read(self, name, answer):
        def read(*args, **kwargs):
            self.asked.append((name, args[2:], kwargs))
            found = answer(*args[2:], **kwargs) if callable(answer) else answer
            if isinstance(found, Exception):
                raise found
            return found
        return read

    def __getattr__(self, name):
        raise ForgeError(0, name, "this test's forge has no answer")


def by_home(hub, there, **where):
    return homes.ByHome(hub, there, registry(**where), "acme")


def collector(gh, *names, control="agents", **more):
    one = steps.Collector(gh, "acme", [{"name": n, "default_branch": "main", "visibility": "private", "private": True} for n in names], NOW, control_repo=control, **more)
    return one


class Addresses(unittest.TestCase):
    def setUp(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            kept = json.load(handle)
        self.numbers, self.forge = kept["numbers"], client(Recorded(kept["asks"]))
        self.gh = homeaddress.by_address(by_home(Hub(moved=("app",)), self.forge, app="forge", site="github"))

    def test_nothing_moved_is_the_client_itself(self):
        hub = Hub()
        self.assertIs(homeaddress.by_address(hub), hub)

    def test_a_real_forges_runs_and_jobs_by_their_address(self):
        runs = self.gh.paginate("repos/acme/app/actions/runs", {"created": ">=2020-01-01T00:00:00Z"}, key="workflow_runs", max_pages=2)
        self.assertEqual({r["workflow_id"] for r in runs}, {"ci.yml", "ok.yml", "slow.yml"})
        self.assertEqual(self.gh.get("repos/acme/app/actions/workflows/ok.yml/runs", per_page=1)["workflow_runs"][0]["workflow_id"], "ok.yml")
        red = next(r for r in runs if r["workflow_id"] == "ci.yml" and r["head_sha"] == self.numbers["red"])
        self.assertEqual(self.gh.get(f"repos/acme/app/actions/runs/{red['id']}")["run_attempt"], 2)
        jobs = self.gh.paginate(f"repos/acme/app/actions/runs/{red['id']}/jobs", {"filter": "latest"}, key="jobs", max_pages=1)
        self.assertIn(("Bad one", "failure"), {(j["name"], j["conclusion"]) for j in jobs})

    def test_what_it_does_not_know_is_an_error_and_never_an_empty_answer(self):
        for path, params in (("repos/acme/app/releases", {}), ("repos/acme/app/actions/runs", {"actor": "x"}), ("repos/acme/app/commits", {}), ("repos/acme/app/git/trees/main", {}),
                             ("repos/acme/app/pulls", {"state": "open"}), ("repos/acme/app/actions/runs/5/jobs", {"filter": "all"})):
            with self.assertRaises(ForgeError, msg=path) as caught:
                self.gh.get(path, **params)
            self.assertTrue(caught.exception.path, path)
        with self.assertRaises(ForgeError):
            self.gh.paginate("repos/acme/app/actions/runs", key="jobs")
        with self.assertRaises(ForgeError):
            self.gh.get("repos/acme/other/pulls/1")         # its home is written nowhere

    def test_a_list_the_forge_ended_early_is_an_error(self):
        there = There(runs_list=([{"id": 1}], False))
        gh = homeaddress.by_address(by_home(Hub(), there, app="forge"))
        with self.assertRaises(ForgeError):
            gh.get("repos/acme/app/actions/runs", per_page=2)
        self.assertEqual(gh.get("repos/acme/app/actions/runs", per_page=1), {"workflow_runs": [{"id": 1}]})

    def test_a_files_commits_are_asked_for_by_its_path(self):
        there = There(commits_touching=lambda path, most: [(path, most)])
        gh = homeaddress.by_address(by_home(Hub(), there, app="forge"))
        self.assertEqual(gh.request("GET", "repos/acme/app/commits", {"path": "docs/x.md", "per_page": 1}), [("docs/x.md", 1)])

    def test_another_repository_is_asked_of_github_as_before(self):
        hub = Hub({"repos/acme/site/actions/runs": {"workflow_runs": [1]}})
        gh = homeaddress.by_address(by_home(hub, There(), app="forge", site="github"))
        self.assertEqual(gh.paginate("repos/acme/site/actions/runs", {"status": "queued"}, key="workflow_runs", max_pages=1), [1])
        self.assertEqual(hub.asked, [("repos/acme/site/actions/runs", {"status": "queued"})])


def run(number, conclusion="failure", **more):
    return {"id": number, "status": "completed", "conclusion": conclusion, "event": "push", "workflow_id": "ci.yml", "name": "ci.yml", "head_branch": "main", "head_sha": SHA,
            "created_at": AT, "updated_at": AT, "html_url": f"https://forge.example.org/run/{number}", **more}


def job(number, name="tests", conclusion="failure", **more):
    return {"id": number, "name": name, "status": "completed", "conclusion": conclusion, "run_attempt": 1, "steps": [], "runner_name": None, "started_at": AT, "completed_at": AT, **more}


FLAKE = "java.lang.IllegalArgumentException: Self-suppression not permitted"


class FailedRuns(unittest.TestCase):
    def test_a_failed_run_is_read_with_its_log(self):
        there = There(runs_list=([run(1)], True), jobs_list=[job(10)], job_said={"step": "Run tests", "text": f"x\n{FLAKE}\n", "notes": []})
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        (found,) = one.failed_runs()
        self.assertEqual((found["place"], found["attempt"], found["jobs"][0]["failed_step"]), ("forge", 1, "Run tests"))
        self.assertIn(FLAKE, found["jobs"][0]["log_tail"])
        self.assertIn("stopped_pods", one.unread_checks)
        self.assertNotIn("flakes", one.unread_checks)

    def test_a_log_that_cannot_be_read_is_not_known_and_its_run_is_no_flake(self):
        def said(number):
            return ForgeError(0, "log", "not whole") if number == 11 else {"step": "", "text": FLAKE, "notes": []}
        there = There(runs_list=([run(1)], True), jobs_list=[job(10), job(11, "other")], job_said=said)
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        self.assertEqual(one.failed_runs(), [])
        self.assertIn("flakes", one.unread_checks)
        self.assertNotIn("flakes", doctor.checks_that_ran({"forge_unknown": {"x": ["app"]}, "unread_checks": sorted(one.unread_checks)}, None, []))

    def test_a_forge_that_is_away_stops_no_other_repository_and_no_check_is_clean(self):
        hub = Hub({"repos/acme/site/actions/runs": {"workflow_runs": []}}, moved=("app",))
        one = collector(by_home(hub, There(runs_list=ForgeError(502, "x", "away")), app="forge", site="github", agents="github"), "app", "site")
        self.assertEqual((one.window_runs("app"), one.window_runs("site")), ([], []))
        self.assertTrue(any(p.startswith("app: ") for p in one.problems), one.problems)
        self.assertLessEqual({"flakes", "workflows"}, one.unread_checks)
        self.assertEqual(len(hub.asked), 1)

    def test_what_is_not_known_forgets_no_read_that_failed_before(self):
        one = collector(by_home(Hub(), There(runs_list=ForgeError(502, "x", "away")), app="forge", agents="github"), "app")
        one.window_runs("app")
        one.not_known("a thing", "app", ("ci_gap",))
        self.assertLessEqual({"flakes", "workflows", "ci_gap"}, one.unread_checks)

    def test_jobs_that_cannot_be_read_clear_no_refused_workflow(self):
        there = There(runs_list=([run(1, path="x.yml")], True), jobs_list=ForgeError(502, "x", "away"))
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        self.assertEqual(one.refused_workflows(), [])
        self.assertIn("workflows", one.unread_checks)
        there = There(runs_list=([run(1, path=".github/workflows/release.yml", name="release.yml")], True), jobs_list=ForgeError(502, "x", "away"))
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        self.assertEqual((one.unpublished(), "unpublished" in one.unread_checks), ([], True))

    def test_a_search_drops_githubs_hits_in_what_moved_and_one_unread_list_loses_no_other(self):
        def hit(name, number):
            return {"repository_url": f"https://api.github.com/repos/acme/{name}", "number": number, "title": "t", "created_at": AT, "labels": []}
        hub = Hub({"search/issues": {"total_count": 3, "items": [hit("site", 1), hit("app", 2), hit("odd", 3)]}})
        for answer, want in (([{"number": 100001, "title": "t", "created_at": AT, "labels": []}], [("site", 1), ("app", 100001)]), (ForgeError(502, "x", "away"), [("site", 1)])):
            one = collector(by_home(hub, There(issues=answer), app="forge", site="github", agents="github"), "app", "site", "odd", left=hub)
            found = one.searched("q", 50, lambda repo: one.gh.issues("acme", repo))
            self.assertEqual([(i["repository_url"].rsplit("/", 1)[1], i["number"]) for i in found["items"]], want)
            self.assertIn("lead_lane", one.unread_checks, "`odd` lives nobody knows where")
        # The control repository, which is in no list of what is worked on.
        there = There(issues=[{"number": 100001, "title": "t", "created_at": AT, "labels": []}])
        hub = Hub({"search/issues": {"items": [hit("agents", 3), hit("site", 1)]}})
        found = collector(by_home(hub, there, agents="forge", site="github"), "site", left=hub).searched("q", 50, lambda repo: there.issues("acme", repo))
        self.assertEqual([i["number"] for i in found["items"]], [1, 100001])
        one = collector(by_home(Hub(), There(issues=[{"number": 100001, "title": "t", "updated_at": AT}]), app="forge", agents="github"), "app", left=Hub())
        lane = one.lead_lane()
        self.assertEqual(([i["number"] for i in lane["items"]], bool(lane["unread"])), ([100001], True), "GitHub away: the forge's part is read, and the rest is said")
        self.assertIn("lead_lane", one.unread_checks)

    def test_a_ghosts_stop_on_the_forge_is_read_and_a_persons_words_are_not(self):
        from agentlib import envfit
        body = envfit.STOP_HEADING + "\n\nThe tool `ripgrep` is not installed here."
        def comments(login):
            return [{"body": body, "created_at": AT, "issue_url": "https://forge/repos/acme/app/issues/100001", "user": {"login": login}}]
        for login, want in (("ghost-builder@forge", 1), ("forge-engine@forge", 1), ("nick", 0), ("somebody@forge", 0)):
            there = There(repo_comments=comments(login), comments=comments(login), issue={"number": 100001, "title": "t"})
            one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app", left=Hub({"/search/issues": {"items": []}}))
            with unittest.mock.patch.object(envfit, "stop_need", lambda _body: ("tool", "ripgrep")):
                self.assertEqual(len(one.agent_stops()), want, login)

    def test_a_re_shoot_workflow_in_the_forges_own_folder_is_found(self):
        text = '[[assets]]\nid = "hero"\nout = "hero.png"\n'
        for others, found in ([".forgejo/workflows/media-reshoot.yml"], True), (["docs/media-reshoot.yml"], False), ([".github/workflows/media-reshoot.yml", ".forgejo/workflows/ci.yml"], False):
            tree = {"tree": [{"path": p, "type": "blob", "sha": SHA} for p in ("media.toml", *others)]}
            there = There(file_text=(text, SHA), tree=tree, file_bytes=text.encode(), branch_sha=lambda name: SHA if name == "main" else None)
            (media,) = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app").media()
            self.assertEqual("reshoot" in media, found, media)

    def test_a_media_manifest_is_read_whole_and_one_that_is_not_proves_nothing(self):
        text = '[[assets]]\nid = "hero"\nout = "hero.png"\nsources = ["a.py"]\n'
        sha = hashlib.sha1(b"blob %d\0" % len(text) + text.encode(), usedforsecurity=False).hexdigest()
        for answer, checked in ((text.encode(), True), (ForgeError(502, "x", "away"), False)):
            there = There(file_text=(text, sha), branch_sha=SHA, tree={"tree": [{"path": "media.toml", "type": "blob", "sha": sha}]}, file_bytes=answer)
            one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app", media_read=True)
            (found,) = one.media()
            self.assertNotIn("reshoot", found)
            self.assertEqual((bool(found.get("assets")), "media" not in getattr(one, "unread_checks", set())), (checked, checked), found)

    def test_no_manifest_counts_only_where_the_branch_is(self):
        for branch, manifest in ((SHA, False), (None, None)):
            one = collector(by_home(Hub(moved=("app",)), There(file_text=(None, None), branch_sha=branch), app="forge", agents="github"), "app", media_read=True)
            (found,) = one.media() or [{"manifest": False}]
            self.assertEqual((found["manifest"], "media" in getattr(one, "unread_checks", set())), (manifest, manifest is None), found)

    def test_a_re_shoot_whose_branch_cannot_be_read_proves_nothing(self):
        one = collector(by_home(Hub(), There(), app="forge", agents="github"), "app", media_read=True)
        for found, unproven in (({"error": "x"}, True), ({}, False)):
            one.unread_checks = set()
            with unittest.mock.patch.object(steps.media, "fetch_repo", lambda *_a: {"repository": "app", "manifest": True, "reshoot": found}):
                one.media()
            self.assertEqual("media" in one.unread_checks, unproven)


class Refused(unittest.TestCase):
    def read(self, runs, jobs):
        one = collector(by_home(Hub(moved=("app",)), There(runs_list=(runs, True), jobs_list=jobs), app="forge", agents="github"), "app")
        return one, one.refused_workflows(), one.failed_runs()

    def test_a_workflow_file_the_forge_cannot_read_is_named_and_is_no_flake(self):
        path = ".github/workflows/broken.yml"
        runs = [run(n, display_title="A change", path=path, created_at=f"2026-12-26T0{n}:00:00Z") for n in (2, 1)]
        one, found, failed = self.read(runs, [job(-20000, "A change")])
        self.assertEqual([(f["path"], f["run_id"]) for f in found], [(path, 2)])
        self.assertEqual((failed, getattr(one, "unread_checks", set())), ([], set()))
        (finding,) = doctor.check_workflows({"refused_workflows": found})
        self.assertIn("The lab forge refused", finding.summary)
        self.assertNotIn("GitHub", finding.title + finding.ticket_body)
        path = ".github/workflows/release.yml"
        one = self.read([run(3, display_title="A change", path=path, name="release.yml", workflow_id="release.yml")], [job(-30000, "A change")])[0]
        self.assertEqual((len(one.refused_workflows()), one.unpublished()), (1, []), "one ticket for it, not two")
        path = ".github/workflows/broken.yml"
        # The same ticket while the file stays broken, whatever is pushed and whichever runs have left the day.
        later, = self.read([run(9, display_title="A change", path=path)], [job(-90000, "A change")])[1]
        self.assertEqual(doctor.check_workflows({"refused_workflows": [later]})[0].fingerprint, finding.fingerprint)

    def test_a_job_that_ran_or_a_later_good_run_is_no_refusal(self):
        path = ".github/workflows/ci.yml"
        old, new = run(1, display_title="A change", path=path, created_at="2026-12-26T01:00:00Z"), run(2, "success", display_title="Next", path=path)
        self.assertEqual(self.read([new, old], [job(-10000, "A change")])[1], [])
        self.assertEqual(self.read([old], [job(12, "A change")])[1], [], "a runner took it")


class Findings(unittest.TestCase):
    def flaked(self, *numbers, place="forge"):
        found = []
        for number in numbers:
            found.append({"repo": "app", "run_id": number, "attempt": 1, "workflow": "ci.yml", "event": "push", "head_branch": "main", "head_sha": SHA, "created_at": AT,
                          "url": f"https://forge.example.org/run/{number}", "same_repo": True, "place": place, "newer_run": False, "pulls": [],
                          "jobs": [{"job_id": number * 10, "name": "tests", "failed_step": "x", "log_tail": FLAKE, "url": "u", "runner_name": "", "attempt": 1, "conclusion": "failure"}]})
        return {"failed_runs": found, "control_repo": "agents", "taken_at": "2026-12-26T09:00:00Z"}

    def test_flakes_on_the_forge_are_one_ticket_and_no_rerun(self):
        first, again = doctor.check_flakes(self.flaked(1, 2), None), doctor.check_flakes(self.flaked(3), None)
        for found in (first, again):
            (one,) = [f for f in found if f.action != "none"]
            self.assertEqual((one.action, one.repo, one.rerun), ("ticket", "app", {}))
            self.assertIn("can't run a failed job again", one.ticket_body)
        twice = self.flaked(4, 5)
        for item in twice["failed_runs"]:
            item["attempt"] = 2
        self.assertEqual(len([f for f in doctor.check_flakes(twice, None) if f.action == "ticket"]), 1, "nor one for each that somebody ran again by hand")
        stuck = {**self.flaked(6), "moved": ["app"], "unpublished": [{"repo": "app", "run_id": 6, "workflow": "release.yml", "path": "release.yml", "updated_at": AT}]}
        self.assertEqual([f.action for f in doctor.check_flakes(stuck, None)], ["none"], "what it didn't publish is a ticket already")
        (late,) = doctor.check_unpublished(stuck)
        self.assertEqual(late.action, "ticket")
        self.assertIn("can't run a failed job again", late.ticket_body)
        self.assertEqual({(f.key, f.fingerprint) for f in first if f.action == "ticket"}, {(f.key, f.fingerprint) for f in again if f.action == "ticket"})
        self.assertTrue(any(f.action == "rerun" for f in doctor.check_flakes({**self.flaked(1), "failed_runs": [{**self.flaked(1)["failed_runs"][0], "place": ""}]}, None)))

    def test_a_re_shoot_on_the_forge_is_a_ticket_not_a_start(self):
        repo = {"repository": "app", "head": SHA, "default_branch": "main", "reshoot": {"workflow": "media-reshoot.yml"},
                "assets": [{"id": "hero", "job": "shots", "state": "stale", "self_start": True, "shell": True}]}
        for more in ({}, {"branch": {"ahead": 1, "sha": SHA}}):
            shot = {**repo, "reshoot": {**repo["reshoot"], **more}}
            (moved,) = [f for f in doctor.check_media({"media": [shot], "moved": ["app"]}) if "reshoot" in f.key]
            self.assertEqual((moved.action, moved.dispatch, moved.pull), ("ticket", {}, {}))
            self.assertIn("hero", moved.ticket_body)
            (stays,) = [f for f in doctor.check_media({"media": [shot], "moved": []}) if "reshoot" in f.key]
            self.assertIn(stays.action, ("dispatch", "open_pr"))

    def test_the_paid_runners_of_a_repository_that_left_have_nothing_to_switch_back(self):
        repo = paidbudget.BUDGETS[0]["repo"]
        data = {"taken_at": "2026-12-26T09:00:00Z", "control_repo": "agents", "paid_ledger": {"since": "x", "through": "y"}}
        spent = {"usd": 249.0, "minutes": 100, "jobs": 3, "labels": {}}
        with unittest.mock.patch.object(paidbudget, "spent", lambda *_a: spent):
            self.assertIn("fallback", [f.action for f in doctor.check_paid_runner_budget(data)])
            (found,) = doctor.check_paid_runner_budget({**data, "moved": [repo]})
        self.assertEqual((found.action, found.fallback), ("none", {}))
        self.assertIn("nothing to switch back", found.summary)


class MainAndWorkflows(unittest.TestCase):
    def test_a_commit_on_the_forges_main_is_proven_by_its_own_checks(self):
        commit = {"sha": SHA, "commit": {"message": "One", "committer": {"date": "2026-12-26T07:00:00Z"}}}
        good = {"id": -1, "name": "CI / x (push)", "status": "completed", "conclusion": "success", "started_at": AT, "completed_at": AT}
        for rows, proven in (([good], True), ([{**good, "conclusion": "failure"}], False), ([], False)):
            there = There(required_checks={"CI / x (push)"}, commits_since=[commit], check_runs=rows)
            one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
            seen: list = []
            found = one.unproven_there("app", "main", "2026-12-25T09:00:00Z", set(), seen)
            self.assertEqual((seen == [SHA], [f["sha"] for f in found]), (proven, [] if proven else [SHA]))

    def test_a_rule_that_cannot_be_read_proves_nothing_and_accuses_nobody(self):
        there = There(required_checks=ForgeError(403, "x", "no"), commits_since=[{"sha": SHA, "commit": {}}])
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        seen: list = []
        self.assertEqual((one.unproven_there("app", "main", AT, set(), seen), seen), ([], []))
        self.assertIn("unproven_main", one.unread_checks)

    def test_a_repository_nothing_checks_is_not_unproven(self):
        commit = {"sha": SHA, "commit": {"message": "One", "committer": {"date": "2026-12-26T07:00:00Z"}}}
        there = There(required_checks=set(), commits_since=[commit], check_runs=[], statuses=[], workflow_paths=[])
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        self.assertEqual(one.unproven_there("app", "main", AT, set(), []), [])

    def test_a_folder_that_cannot_be_read_gives_no_finding_from_before(self):
        kept = {"tree": "x", "branch": "main", "gaps": [{"path": "ci.yml"}], "tools": {}}
        one = collector(by_home(Hub(moved=("app",)), There(workflow_paths=ForgeError(502, "x", "away")), app="forge", agents="github"), "app", workflow_cache={"app": kept})
        self.assertEqual(one.workflow_files(), ([], {"app": kept}))
        there = There(workflow_paths=["w/ci.yml"], dir_list=[{"name": "ci.yml", "type": "file", "sha": "x"}], file_text=(None, None))
        gone = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        gone.workflow_files()
        self.assertIn("ci_gap", gone.unread_checks)
        one.gh._gh._forge.workflow_paths = There(x=ForgeError(404, "x", "no such branch")).x
        self.assertEqual(one.workflow_files(), ([], {"app": kept}), "a branch that isn't found is no empty folder")
        self.assertIn("ci_gap", one.unread_checks)

    def test_a_pin_whose_source_moved_is_not_known_and_stops_nothing(self):
        hub = Hub({"search/commits": {"items": [{"sha": SHA, "repository": {"name": "app"}}]}})
        one = collector(by_home(Hub(moved=("app",)), There(), app="forge", agents="github"), "app", left=hub)
        self.assertEqual(one.source({"image": "app", "sha": SHA}, {"app"}), {"repo": "app"})

    def test_a_repository_that_isnt_found_there_is_not_one_without_the_file(self):
        """The forge's 404 for the repository is no word on the file: no old copy, no missing manifest."""
        from types import SimpleNamespace
        job = SimpleNamespace(id="watch", mirrors="app:docs/x.md#Notes", mirrors_sha256="abc")
        gone = ForgeError(404, "app", "Not Found")
        for branch, said in ((SHA, True), (None, False), (gone, False)):
            there = There(file_text=(None, None), repo=gone if branch is gone else {"name": "app", "full_name": "acme/app", "default_branch": "main", "archived": False, "private": True}, branch_sha=branch)
            one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app", media_read=True)
            with unittest.mock.patch("agentlib.schedules.load_all", lambda _d: [job]):
                rows = one.mirrors("x")
            self.assertEqual((len(rows), bool(one.problems)), (1, False) if said else (0, True), "a file that is gone is said, one that isn't read is not")
            self.assertEqual(one.media() == [], said)
            self.assertEqual({"mirrors", "media"} <= getattr(one, "unread_checks", set()), not said)

    def test_a_failed_search_for_stops_proves_nothing(self):
        for home in ("forge", "github"):
            one = collector(by_home(Hub(), There(repo_comments=[]), app=home, agents="forge" if home == "github" else "github"), "app", left=Hub())
            self.assertEqual(one.agent_stops(), [])
            self.assertIn("lane_needs", one.unread_checks, home)

    def test_a_failed_run_without_a_job_is_no_clean_run(self):
        there = There(runs_list=([run(1)], True), jobs_list=([], True))
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        self.assertEqual((one.failed_runs(), one.refused_workflows()), ([], []))
        self.assertTrue({"flakes", "workflows"} <= one.unread_checks)

    def test_the_digests_of_an_unmoved_control_repository_are_searched_at_github(self):
        def said(q):
            return {"items": [{"number": 9, "title": "Digest", "repository_url": "https://api.github.com/repos/acme/agents"}] if "label:digest" in q else []}
        class Left(Hub):
            def get(self, path, **params):
                return said(params["q"]) if path == "search/issues" else super().get(path, **params)
        one = collector(by_home(Hub(), There(issues=[]), app="forge", agents="github"), "app", left=Left())
        with unittest.mock.patch("agentlib.schedroute.tracker", lambda _cfg: ("plane",)), unittest.mock.patch("agentlib.config.load", lambda *_a, **_k: None), \
                unittest.mock.patch.object(one, "status_feed", lambda: ({}, "")):
            found = one.schedule_filing()
        self.assertIn(9, [i["number"] for i in found["issues"] if i.get("record")], found)

    def test_a_paid_month_github_did_not_give_proves_nothing(self):
        with unittest.mock.patch.object(paidbudget, "BUDGETS", [{**paidbudget.BUDGETS[0], "repo": "app"}]):
            for home in ("forge", "github"):
                one = collector(by_home(Hub(), There(), app=home, agents="forge" if home == "github" else "github"), "app", left=Hub())
                one.paid_ledger()
                self.assertIn("paid_runner_budget", one.unread_checks, home)

    def test_a_workflow_for_one_candidate_alone_is_a_gap(self):
        text = "on:\n  push:\n    branches: [main, %s]\njobs:\n  t:\n    runs-on: x\n"
        self.assertIsNotNone(doctor.ci_gaps(text % "candidate/pr-1", "main", before=steps.CANDIDATES))
        self.assertIsNone(doctor.ci_gaps(text % '"candidate/**"', "main", before=steps.CANDIDATES))

    def test_an_unread_list_of_runs_counts_against_every_check_made_from_it(self):
        one = collector(by_home(Hub(moved=("app",)), There(), app="forge", agents="github"), "app")
        one.unproven("Collector.window_runs.<locals>.<lambda>")
        self.assertTrue({"runner_deaths", "lost_runs", "infra_holds", "idle_fleet", "flakes", "lanes", "stuck"} <= one.unread_checks)

    def test_a_scheduled_publish_perhaps_started_again_on_the_forge_closes_nothing(self):
        """Its failed run is then in no list of failures, and the forge's list doesn't say that it is a second attempt."""
        path = ".github/workflows/release.yml"
        def timed(number, conclusion, **more):
            return run(number, conclusion, event="schedule", path=path, name="release.yml", workflow_id="release.yml", **more)
        for runs, closes in (([timed(2, None, status="in_progress")], False), ([timed(2, "cancelled")], False), ([timed(3, "success"), timed(2, "cancelled")], True)):
            def listed(*_args, status=None, event=None, runs=runs, **_kwargs):
                return [r for r in runs if (status is None or status in (r["status"], r["conclusion"])) and event in (None, r["event"])], True
            one = collector(by_home(Hub(moved=("app",)), There(runs_list=listed, workflow_paths=[path]), app="forge", agents="github"), "app")
            self.assertEqual(one.timed_runs("app", "main"), [])
            self.assertEqual("unpublished" in doctor.checks_that_ran({"checks": ["unpublished"]}, None, one.problems), closes, (runs, one.problems))
            self.assertEqual(getattr(one, "unread_checks", set()), set(), one.problems)

    def test_a_commit_whose_home_was_lost_half_way_is_not_proven(self):
        """`_proof` stands in no `attempt`: what the forge didn't answer it is marked all the same."""
        commit = {"sha": SHA, "commit": {"message": "A change", "tree": {"sha": "b" * 40}, "committer": {"date": AT}}}
        for error in (ForgeError(503, "", "busy"), GitHubError(502, "GET", "x", "away")):
            hub = Hub({"repos/acme/app/commits": [commit]})
            hub.workflow_paths = lambda *_args: [".github/workflows/ci.yml"]
            one = collector(hub, "app")
            with unittest.mock.patch.object(one, "_proof", side_effect=error) as asked:
                self.assertEqual(one.unproven_main(), [])
            asked.assert_called_once()
            self.assertIn("unproven_main", one.unread_checks)

    def test_a_list_two_checks_are_made_from_counts_against_both(self):
        """`stalled_pulls` also names the pull requests without checks, and `shipping_stuck` the lab's own open one."""
        one = collector(by_home(Hub(), There(open_pulls=ForgeError(503, "", "busy")), app="forge", agents="github"), "app")
        self.assertEqual(one.open_pulls("app"), [])
        self.assertLessEqual({"stalled_pulls", "no_checks", "shipping_stuck"}, one.unread_checks)
        one = collector(by_home(Hub(), There(open_pulls=[{"number": 5}]), app="forge", agents="github"), "app")
        self.assertEqual(one.no_checks(), [])
        self.assertEqual(one.unread_checks, {"no_checks", "stalled_pulls"}, "whether its checks began isn't known there")

    def test_an_answer_that_is_no_list_is_no_empty_list(self):
        for answer in ({}, False, "", None):
            one = collector(by_home(Hub(), There(), app="forge", agents="github"), "app", left=Hub())
            self.assertEqual(one.from_left("app: releases", lambda answer=answer: answer, "tags_and_releases"), [])
            self.assertIn("tags", one.unread_checks, repr(answer))
        one = collector(by_home(Hub(), There(), app="forge", agents="github"), "app", left=Hub())
        self.assertEqual(one.from_left("app: releases", lambda: [], "tags_and_releases"), [])
        self.assertNotIn("tags", getattr(one, "unread_checks", set()), "none is an answer")

    def test_a_conflict_on_the_forge_is_found_and_a_draft_there_is_not_taken_for_none(self):
        row = lambda number: {"number": number, "title": "t", "html_url": "x", "head": {"sha": SHA, "ref": "x", "repo": {"full_name": "acme/app"}}, "base": {"ref": "main"},
                              "labels": [], "user": {"login": "ada"}, "updated_at": AT}
        there = There(open_pulls=[row(1), row(2), row(3)], pull_conflicts={1: "CONFLICTING", 2: "DRAFT", 3: "MERGEABLE"}, behind_many={("main", SHA): 4})
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        one.wait = lambda _seconds: self.fail("nothing more to know in a moment")
        self.assertEqual([(p["number"], p["behind_by"]) for p in one.stalled_pulls()], [(1, 4)])
        self.assertEqual(one.beyond["keys"], ["stalled:app#2"])
        away = collector(by_home(Hub(moved=("app",)), There(open_pulls=[row(1)]), app="forge", agents="github"), "app")
        away.wait = lambda _seconds: None
        self.assertEqual((away.stalled_pulls(), away.unread_checks), ([], {"stalled_pulls"}))

    def test_a_day_longer_than_either_list_of_the_control_repository_is_cut_for_both(self):
        """Its code's runs are the forge's and its own GitHub's: a run in either list's missing part is no answer."""
        full = steps.MAX_RUN_PAGES * 100
        for forge_runs, github_runs, oldest in ((full, 3, 1), (3, full, 9_000_001), (full, full, 9_000_001), (3, 3, None)):
            with self.subTest(forge=forge_runs, github=github_runs):
                hub = Hub({"repos/acme/agents/actions/runs": {"workflow_runs": [run(9_000_000 + n) for n in range(github_runs, 0, -1)]}})
                there = There(runs_list=([run(n) for n in range(forge_runs, 0, -1)], True))
                gh = homes.ByHome(hub, there, registry(agents="forge"), "acme", records=("agents", lambda *_a: False))
                one = collector(gh, "agents")
                self.assertEqual(len(one.window_runs("agents")), forge_runs + github_runs)
                self.assertEqual(one.beyond.get("runs", {}).get("agents"), oldest)

    def test_a_queue_that_isnt_read_leaves_the_other_checks_proven(self):
        one = collector(by_home(Hub(), There(), app="forge", agents="github"), "app")
        self.assertEqual(one.status_runs("app", "queued"), [])
        self.assertIn("stuck", one.unread_checks)
        self.assertNotIn("media", one.unread_checks)

    def test_releases_github_did_not_give_prove_nothing(self):
        releases = {"repos/acme/app/releases": [{"tag_name": "v1", "published_at": AT}]}
        for answers in ({}, releases):
            for home in ("forge", "github"):
                one = collector(by_home(Hub(), There(), app=home, agents="forge" if home == "github" else "github"), "app", left=Hub(answers))
                one.tags_and_releases()
                self.assertLessEqual({"tags", "channel"}, one.unread_checks, home)
        one = collector(by_home(Hub(), There(), app="forge", agents="github"), "app", left=Hub({"repos/acme/app/releases": []}))
        one.tags_and_releases()
        self.assertNotIn("tags", getattr(one, "unread_checks", set()), "none there is an answer")

    def test_a_release_is_compared_from_the_commit_its_tag_names_on_github(self):
        asked = []
        hub = Hub({"repos/acme/app/commits/v1": {"sha": SHA}})
        there = There(issues=[{"number": 100001, "title": "Release", "body": "", "labels": []}], workflow_paths=[], runs_list=([], True),
                      compare=lambda base, head, **_k: asked.append((base, head)) or {"status": "ahead", "ahead_by": 1, "commits": []})
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app", left=hub)
        releases = [{"repo": "app", "list": [{"tag": "v1", "published_at": "2026-12-01T00:00:00Z"}]}]
        one.release_schedule(releases)
        self.assertEqual(asked, [(SHA, "main")])
        one.left = Hub()
        one.release_schedule(releases)
        self.assertIn("release_stalled", one.unread_checks)

    def test_the_folder_the_forge_uses_is_read_and_a_test_branch_counts_as_before_the_merge(self):
        texts = {".forgejo/workflows/ci.yml": "on:\n  push:\n    branches: ['candidate/**', main]\njobs: {}\n", ".forgejo/workflows/late.yml": "on:\n  push:\n    branches: [main]\njobs: {}\n"}
        there = There(workflow_paths=sorted(texts), dir_list=[{"name": n.rsplit("/", 1)[1], "type": "file", "sha": n} for n in texts],
                      file_text=lambda path, ref: (texts[path], "blob"))
        one = collector(by_home(Hub(moved=("app",)), there, app="forge", agents="github"), "app")
        (found,), cache = one.workflow_files()
        self.assertEqual([g["path"] for g in found["gaps"]], [".forgejo/workflows/late.yml"])
        # The same folder again: nothing but the folder is read.
        one.workflow_cache, one.gh._gh._forge.asked[:] = cache, []
        (same,), _ = one.workflow_files()
        self.assertEqual((same["gaps"], [a[0] for a in there.asked]), (found["gaps"], ["workflow_paths", "dir_list"]))



PINNED, NEWER, NEWEST = "1" * 40, "2" * 40, "3" * 40
DIGEST = "sha256:" + "d" * 64
SOURCES = """store: 192.0.2.5:5000
sources:
  - name: engine-lead
    image: ghcr.io/acme/engine-lead
    repo: acme/app
    workflow: lead.yml
    lab: engine/engine-lead
    workloads:
      - {namespace: lead, deployment: lead, container: lead}
  - name: site
    image: ghcr.io/acme/site
    repo: acme/site
"""
PUBLISH = """name: Publish lab images
jobs:
  which:
    name: Which images this changes
    runs-on: lab-small-arm64
  publish:
    name: Publish
    runs-on: lab-candidate-amd64
"""
BUILDER = 'IMAGES = {\n    "engine-lead": ("lead", "lead/Dockerfile", "."),\n}\n'


def values(kept="192.0.2.5:5000/engine/engine-lead"):
    return f'image:\n  repository: {kept}\n  tag: "sha-{PINNED}"\n  digest: "sha256:{"e" * 64}"\n'


def notice(sha, image="engine-lead", digest=DIGEST):
    return {"annotation_level": "notice", "title": "lab-pin", "message": f"engine/{image}:sha-{sha}@{digest}"}


class LabRepository(unittest.TestCase):
    """The lab's own repository and the images it pins, both on the forge."""

    def there(self, **more):
        self.checks = {}
        self.files = {"pins/sources.yaml": SOURCES, "helm/lead/values.yaml": values(), ".forgejo/workflows/lab-images-publish.yml": PUBLISH,
                      ".forgejo/lab_publish.py": BUILDER, "lead/Dockerfile": "FROM x\nCOPY scripts/lead.py /app/\n"}
        self.jobs = {13: [job(130, "Publish (engine-broker)", "failure"), job(131, "Publish (engine-lead)", "success", completed_at="2026-12-26T06:00:00Z")],
                     12: [job(120, "Publish (engine-lead)", "success", completed_at="2026-12-26T02:00:00Z")], 11: [job(110, "Publish (engine-lead)", "success")]}
        runs = [run(13, "failure", head_sha=NEWEST, event="push"), run(12, "success", head_sha=NEWER, event="push"), run(11, "success", head_sha=PINNED, event="push")]
        return There(**{"tree": {"tree": [{"path": path} for path in self.files]}, "files_many": lambda _ref, paths: {p: self.files.get(p, "") for p in paths},
                        "file_text": lambda path, *_ref: (self.files.get(path), "b" * 40), "runs_list": lambda **_asked: (runs, True), "jobs_list": lambda number, **_: self.jobs[number],
                        "job_said": lambda _number: {"step": "", "text": "", "notes": [notice(NEWEST)]}, "repo": {"default_branch": "main"}, "branch_sha": SHA,
                        "compare": lambda *_a, **_k: {"status": "ahead", "ahead_by": 4, "files": [], "commits": []}, "commit": {"sha": PINNED, "commit": {"committer": {"date": AT}}},
                        "required_checks": ["Unit tests"], "check_runs": lambda sha: [{"name": "Unit tests", "status": "completed", "conclusion": self.checks.get(sha, "success")}],
                        **more})

    def of(self, there, hub=None, **where):
        one = collector(by_home(hub or Hub(moved=("app", "lab")), there, **{"app": "forge", "lab": "forge", "agents": "github", **where}), "app", "lab", lab_repo="lab",
                        left=Hub())
        return one

    def test_a_newer_build_on_the_forge_is_found_with_its_digest(self):
        one = self.of(self.there())
        (pin,) = one.pins()
        self.assertEqual((pin["latest"]["sha"], pin["latest"]["digest"], pin["newer_since"], pin["platforms"]), (NEWEST, DIGEST, "2026-12-26T02:00:00Z", ["linux/amd64"]))
        self.assertEqual(vars(one).get("unread_checks", set()), set())
        self.assertEqual(one.problems, [])
        (found,) = doctor.check_pins({"taken_at": AT, "lab_repo": "lab", "pins": [dict(pin, scheduling={"archs": ["amd64"], "hosts": []})]}, None)
        self.assertEqual((found.action, found.repo), ("pr", "lab"))
        self.assertIn(DIGEST, found.ticket_body)

    def test_a_build_whose_commit_failed_a_required_check_does_not_count(self):
        there = self.there()
        self.checks[NEWEST] = "failure"
        (pin,) = self.of(there).pins()
        self.assertEqual((pin["latest"]["sha"], pin["newer_since"]), (NEWER, "2026-12-26T02:00:00Z"))
        there = self.there()
        self.checks.update({NEWEST: "failure", NEWER: "failure"})
        one = self.of(there)
        (pin,) = one.pins()
        self.assertIsNone(pin["latest"])
        self.assertEqual(vars(one).get("unread_checks", set()), set())

    def test_the_pinned_build_being_the_newest_is_a_clean_pass(self):
        there = self.there()
        self.jobs[13], self.jobs[12] = self.jobs[13][:1], [job(121, "Which images this changes", "success")]
        one = self.of(there)
        (pin,) = one.pins()
        self.assertIsNone(pin["latest"])
        self.assertEqual(vars(one).get("unread_checks", set()), set())

    def test_a_pin_still_in_githubs_registry_moves_to_the_labs_store(self):
        there = self.there()
        self.files["helm/lead/values.yaml"] = values("ghcr.io/acme/engine-lead")
        (pin,) = self.of(there).pins()
        self.assertEqual(pin["moves_to"], "192.0.2.5:5000/engine/engine-lead")
        (found,) = doctor.check_pins({"taken_at": AT, "lab_repo": "lab", "pins": [pin]}, None)
        self.assertIn("192.0.2.5:5000/engine/engine-lead", found.ticket_body)

    def test_what_cannot_be_read_is_no_clean_pass(self):
        away = ForgeError(503, "", "busy")
        for what in ({"runs_list": away}, {"jobs_list": away}, {"job_said": away}, {"compare": away}, {"tree": away}, {"required_checks": away}, {"check_runs": away}):
            one = self.of(self.there(**what))
            one.pins()
            self.assertIn("pins", one.unread_checks, what)

    def test_an_image_in_no_list_is_not_known(self):
        there = self.there()
        self.files["pins/sources.yaml"] = "sources: []\n"
        one = self.of(there)
        self.assertEqual(one.pins(), [])
        self.assertIn("pins", one.unread_checks)
        self.assertIn("engine-lead", " ".join(one.problems))

    def test_more_runs_than_are_read_is_not_known(self):
        there = self.there(runs_list=lambda **_: ([run(n, "success", head_sha=NEWER, event="push") for n in range(100, 100 + steps.MAX_STORE_RUNS)], False), jobs_list=[job(1, "Publish (another)", "success")])
        one = self.of(there)
        (pin,) = one.pins()
        self.assertIsNone(pin["latest"])
        self.assertIn("pins", one.unread_checks)

    def test_a_change_no_build_came_after_is_drift_there_too(self):
        there = self.there(compare=lambda *_a, **_k: {"status": "ahead", "ahead_by": 1, "files": [{"filename": "scripts/lead.py"}], "commits": []},
                           commits_touching=[{"sha": NEWER, "commit": {"committer": {"date": "2026-12-26T09:00:00Z"}}}, {"sha": "9" * 40, "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}}}])
        self.jobs[13] = self.jobs[12] = [job(121, "Which images this changes", "success")]
        (pin,) = self.of(there).pins()
        self.assertEqual(pin["drift"], {"files": ["scripts/lead.py"], "oldest_at": "2026-12-26T09:00:00Z", "dockerfile": "lead/Dockerfile"})

    def test_the_labs_own_files_are_read_where_they_live(self):
        there = self.there(dir_list=[{"name": "acme.yaml", "path": "helm/business/businesses/acme.yaml", "type": "file"}], commits_touching=[])
        self.files["helm/merge-queue/values.yaml"] = "required:\n  app: [Unit tests]\n"
        self.files["images/agent-shell/tools.json"] = "{}"
        one = self.of(there)
        self.assertEqual(one.required_checks(), [{"repo": "app", "names": ["Unit tests"]}])
        one.shell_tools()
        one.lanes()
        self.assertEqual(one.business_lanes(), [])
        self.assertIn(("dir_list", ("helm/business/businesses", None), {}), there.asked)
        self.assertEqual(getattr(one, "forge_unknown", {}), {})

    def test_the_running_checks_word_is_not_known_there_and_outages_still_count(self):
        one = self.of(self.there())
        self.assertEqual(one.lab_running(), {"workloads": [{"source": "engine-lead", "namespace": "lead", "deployment": "lead"}], "state": None, "state_at": None})
        self.assertIn("lab", one.forge_unknown["the last lines of a pinned service that broke"])
        self.assertNotIn("outages", one.unread_checks)

    def test_the_pin_bots_pull_request_there_is_known_by_its_branch(self):
        pull = {"number": 7, "title": "Lab follows main: engine-lead", "html_url": "u", "created_at": "2026-12-25T01:00:00Z", "draft": False, "labels": [],
                "user": {"login": "lab-pins@forge"}, "base": {"ref": "main"}, "head": {"ref": doctor.PIN_PULL_BRANCH, "repo": {"full_name": "acme/lab"}}}
        found = self.of(self.there(open_pulls=[pull])).pin_pull()
        self.assertEqual((found["number"], found["queued"]), (7, None))
        self.assertNotIn("merge queue.", doctor._pin_pull_stuck({"pin_pull": found, "lab_repo": "lab"}, NOW)[0].evidence[0])

    def test_nothing_moved_asks_nothing_more(self):
        hub = Hub()
        one = collector(hub, "app", "lab", lab_repo="lab")
        one.texts = lambda _repo, paths, _ref: {path: values("ghcr.io/acme/engine-lead") for path in paths}
        hub.answers["repos/acme/lab/git/trees/main"] = {"tree": [{"path": "helm/lead/values.yaml"}]}
        one.pins()
        self.assertFalse([path for path, _ in hub.asked if "pins/sources" in path])


class StoreWords(unittest.TestCase):
    def test_a_notice_counts_for_its_own_image_and_commit(self):
        self.assertEqual(doctor.store_digest([notice(NEWEST)], "engine-lead", NEWEST), DIGEST)
        self.assertEqual(doctor.store_digest([notice(NEWEST)], "engine-lead", NEWER), "")
        self.assertEqual(doctor.store_digest([notice(NEWEST)], "lead", NEWEST), "")
        self.assertEqual(doctor.store_digest([dict(notice(NEWEST), title="other")], "engine-lead", NEWEST), "")
        self.assertEqual(doctor.store_digest([notice(NEWEST), notice(NEWEST, digest="sha256:" + "f" * 64)], "engine-lead", NEWEST), "")

    def test_the_sources_and_the_builders_table(self):
        self.assertEqual(doctor.parse_pin_sources(SOURCES), ({"engine-lead": "app"}, "192.0.2.5:5000"))
        self.assertEqual(doctor.store_dockerfile_of(BUILDER, "engine-lead"), ("lead/Dockerfile", ""))
        self.assertIsNone(doctor.store_dockerfile_of(BUILDER, "lead"))
        self.assertEqual(doctor.store_runner(PUBLISH), ["lab-candidate-amd64"])

    def test_a_pin_in_the_labs_store_in_one_line(self):
        (pin,) = doctor.parse_pins(f"x:\n  image: 192.0.2.5:5000/engine/engine-lead:sha-{PINNED}@{DIGEST}\n", "f", "acme")
        self.assertEqual((pin["image"], pin["store"], pin["digest"]), ("engine-lead", "192.0.2.5:5000", DIGEST))
        self.assertEqual(doctor.parse_pins(f"image: other.io/engine/engine-lead:sha-{PINNED}\n", "f", "acme"), [])

if __name__ == "__main__":
    unittest.main()
