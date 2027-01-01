"""The scheduled runs over repositories that live on the lab's forge
(agentlib/homes.py): every test of tests/test_review_and_schedule.py's
schedule steps again, with its repositories there. Their tickets, checks and
files are read there and their tickets filed there; GitHub is asked nothing
about them, and this repository's records and digests stay where they are."""
import contextlib
import dataclasses
import io
import json
import os
import re
import tempfile
import unittest
import urllib.parse
from unittest import mock

import fake_github as fx  # noqa: I001  (it puts scripts/ on the path)
import schedule
import test_review_and_schedule as both
from test_doctor_planner_history import CONCLUSIONS, STATUSES, Page, RunsGitHub
from test_homes import NeverAsked, as_forge

from agentlib import config, github, handoff, homes, markers, projects, runtime, schedules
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

    def test_tickets_that_cannot_be_read_are_never_no_tickets(self):
        for error, goes_on in ((homes.NoPass(0, "", "this job has no pass for it"), True), (ForgeError(0, "", "no answer"), False), (ForgeError(503, "", "no answer"), False)):
            gh = homes.ByHome(NeverAsked(self.gh), error, projects.parse(PLACES.replace("home: github", "home: forge")), fx.ORG, records=homes._records(fx.cfg()))
            for read in (lambda gh=gh: schedule.own_tickets(fx.cfg(), gh), lambda gh=gh: schedule.decision_inputs(fx.cfg(), gh, [])):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.nullcontext() if goes_on else self.assertRaises(ForgeError):
                    found, why = read()
                    self.assertEqual(found, [])
                    self.assertIn("could not be read", why)


COMMIT = {"sha": fx.SHA, "commit": {"message": "The first", "author": {"name": "A person", "date": "2026-11-01T00:00:00Z"}, "committer": {"date": "2026-11-01T00:00:00Z"}}, "parents": []}
# What each question may carry, and the shape of each value, of what GitHub publishes for it (https://github.com/github/rest-api-description).
DAY, TIME, COMMITTISH = r"\d{4}-\d\d-\d\d", r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", f"main|{fx.SHA}"
WAY, OPEN = {"direction": "asc|desc"}, {"state": "open|closed|all"}
PAGED = RunsGitHub.PAGE
RUNS = {**PAGED, "branch": "main", "event": "push|schedule", "status": "|".join(sorted(STATUSES | CONCLUSIONS)), "created": f">={DAY}|>={TIME}"}
SEARCH = {**PAGED, "q": r"(?s).*\S.*", "order": "asc|desc"}
REPO = r"repos/[^/]+/[^/]+"
# The workflows this repository has, as its list and their runs both say; none has run. No other repository has one.
FLOWS = ("clock-ahead.yml", "heartbeat.yml", "schedule.yml", "tick.yml", "work.yml")


def flows(test, row, path="", _params=None):
    """The list of a repository's workflows, or the runs of one it has."""
    here = FLOWS if row["name"] == test.cfg.control_repo else ()
    if path.endswith("/runs"):
        return {"total_count": 0, "workflow_runs": []} if path.split("/")[-2] in here else None
    return {"total_count": len(here), "workflows": [{"id": n, "name": name, "path": f".github/workflows/{name}", "state": "active"} for n, name in enumerate(here, 1)]}


# (the address, the parameters it is asked by, the ones it can't be asked without, what it answers or how that is found (None: 404), its page under https://docs.github.com/en/rest/)
ROUTES = (
    (REPO, {}, "", lambda _test, row, *_: dict(row), "repos/repos#get-a-repository"),
    (REPO + r"/branches/main", {}, "", {"name": "main", "protected": True, "commit": COMMIT}, "branches/branches#get-a-branch"),
    (REPO + r"/vulnerability-alerts", {}, "", "", "repos/repos#check-if-vulnerability-alerts-are-enabled-for-a-repository"),
    (REPO + r"/commits", {**PAGED, "sha": COMMITTISH, "since": TIME}, "",
     lambda _test, _row, _path, params: [COMMIT] if params.get("since", "") <= COMMIT["commit"]["committer"]["date"] else [], "commits/commits#list-commits"),
    (REPO + r"/contents(/.+)?", {"ref": COMMITTISH}, "",
     lambda _test, _row, path, _params: [{"type": "file", "name": "LICENSE", "path": "LICENSE", "size": 1, "sha": fx.SHA}] if path == "contents" else None,
     "repos/contents#get-repository-content"),
    (REPO + r"/git/ref/.+", {}, "", None, "git/refs#get-a-reference"),
    (REPO + rf"/git/trees/({COMMITTISH})", {"recursive": "1|true"}, "",
     {"sha": fx.SHA, "truncated": False, "tree": [{"path": "LICENSE", "type": "blob", "mode": "100644", "size": 1, "sha": fx.SHA}]}, "git/trees#get-a-tree"),
    (REPO + r"/actions/workflows", PAGED, "", flows, "actions/workflows#list-repository-workflows"),
    (REPO + r"/actions/workflows/[^/]+/runs", RUNS, "", flows, "actions/workflow-runs#list-workflow-runs-for-a-workflow"),
    (REPO + r"/actions/runs", RUNS, "", {"total_count": 0, "workflow_runs": []}, "actions/workflow-runs#list-workflow-runs-for-a-repository"),
    (REPO + r"/issues", {**PAGED, **OPEN, **WAY, "sort": "created|updated|comments", "creator": r"[^/\s]+", "labels": r"[^,]+(,[^,]+)*", "since": TIME}, "",
     lambda test, *asked: test.tickets(*asked), "issues/issues#list-repository-issues"),
    (REPO + r"/actions/permissions/workflow", {}, "", {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False},
     "actions/permissions#get-default-workflow-permissions-for-a-repository"),
    (REPO + r"/pulls", {**PAGED, **OPEN, **WAY, "sort": "created|updated|popularity|long-running"}, "", [], "pulls/pulls#list-pull-requests"),
    (REPO + r"/releases", PAGED, "", [], "releases/releases#list-releases"),
    (r"search/issues", {**SEARCH, "sort": "comments|created|updated"}, "q", {"total_count": 0, "incomplete_results": False, "items": []}, "search/search#search-issues-and-pull-requests"),
    (r"search/code", {**SEARCH, "sort": "indexed"}, "q", {"total_count": 0, "incomplete_results": False, "items": []}, "search/search#search-code"),
)


class EveryJobWithoutAPass(unittest.TestCase):
    """The first night after agents moved (Dec 28, 2026) a scheduled job at GitHub stopped in Prepare and thirty went on without
    their own digests: a run there gets no pass for the forge (docs/security.md, "A run's pass"), and that hid what was still at
    GitHub. So every job here that is on, against an empty GitHub, with this repository on the forge and no pass."""

    def setUp(self):
        self.cfg = fx.own_business()
        listed = projects.load_homes()
        self.homes = dataclasses.replace(listed, projects=tuple(dataclasses.replace(p, home="forge" if p.name == self.cfg.control_repo else "github") for p in listed.projects))
        self.rows = [{**fx.repo(p.name, public=p.visibility != "private"), "id": p.github_id or n, "owner": {"login": self.cfg.org}} for n, p in enumerate(listed.projects, 1)]
        self.digest = {"number": 7, "title": "An earlier digest", "body": "What was said yesterday.", "state": "open", "user": {"login": fx.ACTIONS_BOT},
                       "labels": [{"name": self.cfg.label("digest")}], "created_at": markers.iso(runtime.now()), "updated_at": markers.iso(runtime.now())}
        self.unknown = []
        client = github.GitHub
        for name, new in (("_open", lambda _gh, *asked, **more: self.answer(*asked, **more)), ("org_repos", lambda _gh, _org: [dict(row) for row in self.rows]),
                          ("is_record", lambda _gh, _number: False)):
            self.patch(client, name, new)
        self.patch(projects, "load_homes", lambda path=None: self.homes)
        self.patch(runtime, "require_actor", lambda _cfg: None)
        self.patch(schedule, "bundle_repos", lambda *_a, **_k: ([], []))

    def patch(self, *what):
        patcher = mock.patch.object(*what)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, method, url, body=None, accept=None, follow=True):
        """GitHub's REST API as far as these jobs ask it (version 2022-11-28, read 2026-12-28; each route's own page is named in
        ROUTES), under the real client: every repository has one commit with one file, no run, no release and no ticket but the
        digest. What isn't there is a 404. A question that is in no row, or carries what its row doesn't take, is refused and fails
        the test, also where GitHub would pass over it in silence (a run's `status` it doesn't know, a page of 101): no wrong
        question is ever answered with "nothing found"."""
        at = urllib.parse.urlsplit(url)
        path, asked = at.path.strip("/"), urllib.parse.parse_qsl(at.query, keep_blank_values=True)
        params = dict(asked)
        if (method, path) == ("POST", "graphql"):
            raise github.GitHubError(502, method, path, "a stand-in")
        known = next((row for row in ROUTES if re.fullmatch(row[0], path)), None)
        if f"{at.scheme}://{at.netloc}" != "https://api.github.com" or method != "GET" or body is not None or known is None:
            self.unknown.append(f"{method} {url}")
            raise github.GitHubError(404, method, path, "Not Found")
        _pattern, takes, needed, said, _page = known
        wrong = {name for name, value in asked if not re.fullmatch(takes.get(name, "(?!)"), value)}
        if wrong or len(params) != len(asked) or (needed and needed not in params):
            self.unknown.append(f"{method} {url}: refused")
            raise github.GitHubError(404 if wrong and wrong <= {"ref", "sha"} else 422, method, path, "Validation Failed")
        parts = path.split("/")
        row = next((row for row in self.rows if parts[:3] == ["repos", self.cfg.org, row["name"]]), None)
        if parts[0] == "repos" and row is None:
            raise github.GitHubError(404, method, path, "Not Found")
        found = said(self, row, "/".join(parts[3:]), params) if callable(said) else said
        if found is None:
            raise github.GitHubError(404, method, path, "Not Found")
        page = Page(found)
        if path.endswith("/vulnerability-alerts"):
            page.truncate(0)            # a 204: no body
        return page

    def tickets(self, row, _path, params) -> list:
        """The one ticket there is, when the question is for it: every label asked for, its state (open, unless said), its writer, its time."""
        if row["name"] != self.cfg.control_repo or params.get("state", "open") not in ("open", "all") or params.get("creator", fx.ACTIONS_BOT) != fx.ACTIONS_BOT:
            return []
        asked = {name for name in params.get("labels", "").split(",") if name}
        return [dict(self.digest)] if asked <= {self.cfg.label("digest")} and params.get("since", "") <= self.digest["updated_at"] else []

    def test_the_stand_in_refuses_a_wrong_question(self):
        here, other = (f"repos/{self.cfg.org}/{name}" for name in (self.cfg.control_repo, next(row["name"] for row in self.rows if row["name"] != self.cfg.control_repo)))
        for ask, status in (("search/code", 422), ("search/issues?q=", 422), ("search/issues?q=x&sort=stars", 422), ("search/repositories?q=x", 404),
                            (f"{here}/actions/workflows/other.yml/runs", 404), (f"{other}/actions/workflows/tick.yml/runs", 404), (f"{here}/actions/runs?status=done", 422),
                            (f"{here}/actions/runs?per_page=101", 422), (f"{here}/actions/runs?page=0", 422), (f"{here}/actions/runs?created=yesterday", 422),
                            (f"{here}/issues?state=done", 422), (f"{here}/issues?state=open&state=all", 422), (f"{here}/issues?sort=name", 422), (f"{here}/issues?since=yesterday", 422),
                            (f"{here}/issues?label=x", 422), (f"{here}/pulls?direction=up", 422), (f"{here}/commits?sha=other", 404), (f"{here}/contents?ref=other", 404),
                            (f"{here}/contents/none.md", 404), (f"{here}/git/trees/other", 404), (f"{here}/branches/other", 404), (f"repos/{self.cfg.org}/not-there/issues", 404)):
            with self.subTest(ask), self.assertRaises(github.GitHubError) as said:
                self.answer("GET", f"https://api.github.com/{ask}")
            self.assertEqual(said.exception.status, status, ask)
        for method, url in (("POST", f"https://api.github.com/{here}/issues"), ("GET", f"https://elsewhere.example/{here}/issues")):
            with self.assertRaises(github.GitHubError):
                self.answer(method, url)
        listed = json.loads(self.answer("GET", f"https://api.github.com/{here}/actions/workflows").read())["workflows"]
        for flow in listed:
            self.assertEqual(json.loads(self.answer("GET", f"https://api.github.com/{here}/actions/workflows/{flow['path'].rsplit('/', 1)[-1]}/runs").read())["total_count"], 0)
        self.assertEqual(len(listed), len(FLOWS))

    def prepared(self, job) -> tuple:
        with tempfile.TemporaryDirectory() as folder:
            environ = {"RUNNER_TEMP": folder, "TMPDIR": folder, "HOME": folder, "GITHUB_OUTPUT": f"{folder}/out", "GITHUB_STEP_SUMMARY": f"{folder}/summary", "GITHUB_ACTIONS": "true",
                       "GITHUB_REPOSITORY": f"{self.cfg.org}/{self.cfg.control_repo}", "GITHUB_REPOSITORY_ID": "1", "GITHUB_RUN_ID": "812", "GITHUB_ACTOR": "github-actions[bot]",
                       "GH_TOKEN": "ghs_x", "AGENTS_ENABLED": "true", "AGENT_SCANNER": "scanner", "IN_SCHEDULE": job, "IN_ACCOUNT": "1", "AGENT_ACCOUNT_COUNT": "1", "PATH": os.environ["PATH"]}
            with mock.patch.dict(os.environ, environ, clear=True), contextlib.redirect_stdout(io.StringIO()) as said:
                code = schedule.prepare()
            area = os.path.join(folder, "unpacked")
            handoff.unpack(os.path.join(folder, "schedule-in.tar"), area)
            read = {}
            for name in ("index.md", "_control.json"):
                with contextlib.suppress(FileNotFoundError), open(os.path.join(area, "data", name), encoding="utf-8") as handle:
                    read[name] = handle.read()
            return code, said.getvalue(), read

    def test_it_goes_through_says_what_it_could_not_read_and_has_its_digests(self):
        here, told, remembered = self.cfg.control_repo, 0, 0
        for job in schedules.load_all(os.path.join(config.repo_root(), "schedules")):
            if not job.enabled:
                continue
            with self.subTest(job.id):
                code, said, read = self.prepared(job.id)
                self.assertEqual(code, 0, said[-2000:])
                self.assertIn("can't be read: this job has no pass for it", said)
                if f"`{here}.json`" in read.get("index.md", ""):
                    told += 1
                    self.assertIn(f"- {here}: _open: 0 this job has no pass for it", read["index.md"])
                    self.assertRegex(read["index.md"], rf"`{here}\.json` \| \w+ \| not known \| not known \| not known \|")
                if "_control.json" in read:
                    found = next(value for key, value in json.loads(read["_control.json"]).items() if key.startswith("digests_last_"))
                    if not job.control_digests:
                        remembered += 1
                        self.assertEqual([d["title"] for d in found], ["An earlier digest"])
        self.assertEqual(sorted(set(self.unknown)), [], "asked of GitHub, and in no row of ROUTES")
        if config.repo_root() and not fx.taken_copy():
            listed = not self.cfg.excluded_reason(next(row for row in self.rows if row["name"] == here))
            self.assertTrue(remembered and (told or not listed), "a test that looked at nothing")


if __name__ == "__main__":
    unittest.main()
