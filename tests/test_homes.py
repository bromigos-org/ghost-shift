"""Each repository is read where it lives (agentlib/homes.py), through the
broker when that is the lab forge (agentlib/forgeroute.py), and one that moved
is never asked of GitHub, nor written there."""
import contextlib
import copy
import dataclasses
import http.server
import inspect
import io
import json
import os
import re
import tempfile
import threading
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, OWNER, SHA, FakeGitHub

from agentlib import batchreads, config, forgeroute, github, homes, mergequeue, moved, origins, planner, projects, readonce, runtime
from agentlib.forgechecks import ForgeChecks
from agentlib.forgeread import ForgeError
from agentlib.forgetickets import Unseen
from agentlib.github import GitHub, GitHubError
from test_batched_reads import busy

from agentlib import incremental
from agentlib.forgetickets import ForgeTickets

ENTRY = "  {}:\n    status: paused\n    about: \"An app for testing.\"\n    visibility: private\n    home: {}\n"


def registry(**where):
    return projects.parse("projects:\n" + "".join(ENTRY.format(name, home) for name, home in where.items()))


class NeverAsked:
    """GitHub, which fails the test when anything about a moved repository is asked of it."""

    def __init__(self, gh, *moved):
        self._gh, self._moved = gh, moved

    def __getattr__(self, name):
        theirs = getattr(self._gh, name)
        if not callable(theirs) or name in ("org_repos",):
            return theirs

        def ask(*args, **kwargs):
            said = json.dumps([args, kwargs], default=str)
            if any(re.search(rf'["/]{name}["/]', said) for name in self._moved):
                raise AssertionError(f"GitHub was asked {name}{args}")
            return theirs(*args, **kwargs)
        return ask


class Forge(FakeGitHub):
    """The forge with what the fake GitHub holds, for the names its client has besides."""
    seen = True

    def repo(self, owner, repo):
        return {"id": 9, "full_name": f"{owner}/{repo}", "name": repo, "default_branch": "main", "archived": False, "private": True}

    def seen_at(self, *_args):
        return self.seen

    def moved_tickets(self, _repo):
        return {}               # made there: tests/test_moved_numbers.py has those that moved

    def _all_pulls(self, _owner, repo):
        return [pull for (name, _number), pull in self.pulls.items() if name == repo]


def as_forge(gh, **more):
    gh.__class__ = type("Made", (Forge,), more)
    return gh


class EveryMethod(unittest.TestCase):
    def test_nothing_of_a_moved_repository_reaches_github(self):
        real = [name for name, _ in inspect.getmembers(github.GitHub, inspect.isfunction) if not name.startswith("_")]
        self.assertGreater(len(real), 60)
        for name in homes.READS:
            self.assertIn(name, real)
            self.assertTrue(callable(getattr(ForgeChecks, name)), name)
        asked = []

        class There:
            def __getattr__(self, name):
                return lambda *a, **k: asked.append(name) or {}
        forge = mock.Mock(spec=ForgeChecks)
        gh = homes.ByHome(There(), forge, registry(app="forge", web="github"), "acme")
        for name in real:
            if name in homes.PLAIN or name in ("org_repos", "closed_issues_many", "comments_many"):
                continue
            del asked[:]
            takes = [p for p in inspect.signature(getattr(github.GitHub, name)).parameters.values() if p.name != "self" and p.default is p.empty and p.kind is p.POSITIONAL_OR_KEYWORD]
            args = [{"owner": "acme", "repo": "app", "path": "repos/acme/app/x", "method": "GET"}.get(p.name, 100001) for p in takes]
            try:
                getattr(gh, name)(*args)
            except (ForgeError, TypeError):
                pass
            self.assertEqual(asked, [], f"{name} of a moved repository was asked of GitHub")
            elsewhere = [{"app": "web", "repos/acme/app/x": "repos/acme/web/x"}.get(a, a) if isinstance(a, str) else a for a in args]
            getattr(gh, name)(*elsewhere)
            self.assertEqual(asked, [name], f"{name} of one that did not move")

    def test_a_question_only_the_incremental_plan_knows_has_an_answer_for_a_moved_repository(self):
        """Its client stands in front of GitHub's, so the walk above sees none of its own. `fresh_issue` was refused for every ticket
        of the first repository that moved: 79 of them were held on their scope (December 29, 2026)."""
        own = [name for name, _ in inspect.getmembers(incremental.Incremental, inspect.isfunction) if not name.startswith("_") and "repo" in inspect.signature(_).parameters]
        self.assertIn("fresh_issue", own)
        for name in own:
            if hasattr(github.GitHub, name):
                continue
            forge = mock.create_autospec(ForgeTickets, instance=True)       # the client of the tickets there: a call it doesn't take fails
            gh = homes.ByHome(NeverAsked(incremental.Incremental(FakeGitHub(), incremental.Objects(), "acme"), "app"), forge, registry(app="forge"), "acme")
            self.assertIs(getattr(gh, name)("acme", "app", 100001), forge.issue.return_value, name)
            self.assertEqual(forge.mock_calls, [mock.call.issue("acme", "app", 100001)], name)

    def test_a_tickets_text_as_it_is_now(self):
        there = Forge()
        there.add_repo("app")
        there.add_issue("app", 100001)
        github_, where = FakeGitHub(), registry(app="forge", web="github", agents="forge")
        for name in ("web", "agents"):
            github_.add_repo(name)
            github_.add_issue(name, 7)
            github_.items[name][0]["body"] = f"GitHub's, of {name}"
        gh = homes.ByHome(NeverAsked(incremental.Incremental(github_, incremental.Objects(), "acme"), "app"), there, where, "acme", records=("agents", lambda _labels: False))
        self.assertEqual(gh.fresh_issue("acme", "app", 100001), there.issue("acme", "app", 100001))
        there.items["app"][0]["body"] = "edited since"
        self.assertEqual(gh.fresh_issue("acme", "app", 100001)["body"], "edited since", "asked again every time")
        self.assertEqual(gh.fresh_issue("acme", "web", 7)["body"], "GitHub's, of web")
        with mock.patch.object(github_, "is_record", lambda number: number == 7, create=True), mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            self.assertEqual(gh.fresh_issue("acme", "agents", 7)["body"], "GitHub's, of agents", "a record of the engine's stays there, by its number, while it runs there")
        there.issue = mock.Mock(side_effect=ForgeError(404, "app/issues/100002", "Not Found"))
        with self.assertRaises(ForgeError):
            gh.fresh_issue("acme", "app", 100002)
        self.assertFalse(hasattr(homes.ByHome(FakeGitHub(), there, where, "acme"), "fresh_issue"), "who has no memory asks `issue`")

    def test_a_write_is_refused(self):
        gh = homes.ByHome(NeverAsked(FakeGitHub(), "app"), Forge(), registry(app="forge"), "acme")
        for name in ("comment", "add_labels", "merge", "close_issue", "create_pull", "dispatch", "put_file", "delete_branch"):
            with self.assertRaises(ForgeError, msg=name):
                getattr(gh, name)("acme", "app", 100001, "x")

    def test_what_the_forge_cannot_do_with_a_run_is_said_as_it_is(self):
        gh = homes.ByHome(NeverAsked(FakeGitHub(), "app"), Forge(), registry(app="forge"), "acme")
        for name, args in (("run_artifacts", (5,)), ("run_artifact", (5, "x")), ("artifact_zip", (5, 9)), ("delete_run_artifacts", (5,))):
            with self.assertRaisesRegex(ForgeError, "is in the session store", msg=name):
                getattr(gh, name)("acme", "app", *args)
        with self.assertRaisesRegex(ForgeError, "nothing was done"):
            gh.cancel_run("acme", "app", 5)

    def test_a_write_goes_to_the_forges_writer_where_there_is_one(self):
        there, here = mock.Mock(), mock.Mock()
        gh = homes.ByHome(here, Forge(), registry(app="forge", web="github"), "acme", write=there)
        gh.create_issue("acme", "app", "t", "b", ["agent"], key="k")
        there.create_issue.assert_called_once_with("acme", "app", "t", "b", ["agent"], key="k")
        gh.create_issue("acme", "web", "t", "b", ["agent"], key="k")
        here.create_issue.assert_called_once_with("acme", "web", "t", "b", ["agent"])
        for name in ("merge", "create_pull", "put_file"):
            with self.assertRaises(ForgeError, msg=name):
                getattr(gh, name)("acme", "app", 100001, "x")
        gh.limit_wait = 7
        self.assertEqual(here.limit_wait, 7)

    def test_a_repository_of_githubs_named_beside_a_number_hides_nothing(self):
        gh = homes.ByHome(NeverAsked(FakeGitHub(), "app"), Forge(), registry(app="forge", web="github"), "acme")
        for address in ("repositories/12/issues?x=/repos/acme/web", "https://api.github.com/repositories/12%3F/repos/acme/web", "/graphql?/repos/acme/web/x"):
            with self.assertRaises(ForgeError, msg=address):
                gh.get(address)
        with self.assertRaises(ForgeError):         # the forge's word is no word about one of GitHub's
            gh.seen_at("acme", "web", 1, "x", "")
        self.assertTrue(gh.seen_at("acme", "app", 100001, "x", ""))

    def test_a_home_nobody_knows_is_asked_for_nowhere(self):
        for known in (None, registry(app="forge")):
            gh = homes.ByHome(NeverAsked(FakeGitHub(), "web"), Forge(), known, "acme")
            for name, args in (("issue", (1,)), ("open_items", ()), ("repo", ()), ("comment", (1, "x"))):
                with self.assertRaises(ForgeError):
                    getattr(gh, name)("acme", "web", *args)
            for address in ("repos/acme/web/compare/a...b", "//repos/acme/web/issues/1", "https://api.github.com/repos/acme/web/issues", "repos/acme%2Fweb/issues", "/repos//acme/web/x?y=1", "repositories/12/issues", "graphql"):
                for ask in (gh.get, gh.paginate, gh.text, lambda path: gh.request("PATCH", path)):
                    with self.assertRaises(ForgeError, msg=address):
                        ask(address)


class ByHome(unittest.TestCase):
    def test_nothing_is_in_front_while_nothing_has_moved(self):
        gh = object()
        self.assertIs(homes.by_home(gh, fx.cfg(), registry=registry(app="github")), gh)
        with mock.patch.object(projects, "load_homes", return_value=registry(app="github")):
            self.assertIs(homes.by_home(gh, fx.cfg()), gh, "a business's own projects.yml")

    def test_a_list_that_does_not_load_or_no_broker_reads_nothing_of_them(self):
        with mock.patch.object(projects, "load_homes", side_effect=projects.ProjectsError("no")), self.assertRaises(ForgeError):
            homes.by_home(FakeGitHub(), fx.cfg()).open_items(fx.ORG, "app")
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": ""}):
            gh = homes.by_home(NeverAsked(FakeGitHub(), "app"), fx.cfg(), str, registry(app="forge"))
        with self.assertRaises(ForgeError):
            gh.open_items(fx.ORG, "app")

    def test_a_repository_keeps_its_number_and_what_it_may_show(self):
        there = FakeGitHub()
        there.org_repos = lambda org: [{"id": 5, "name": "app", "archived": True, "default_branch": "old", "private": True, "visibility": "private"}, {"id": 6, "name": "web"}]
        gh = homes.ByHome(there, Forge(), registry(app="forge", web="github"), "acme")
        app, web = gh.org_repos("acme")
        self.assertEqual((app["id"], app["archived"], app["default_branch"], app["private"], app["place"]), (5, False, "main", True, "forge"))
        self.assertEqual(web, {"id": 6, "name": "web"})
        self.assertEqual(gh.repo("acme", "app")["id"], 5)
        self.assertNotIn("id", homes.ByHome(there, Forge(), registry(app="forge"), "acme").repo("acme", "app"))
        public = projects.parse("projects:\n" + ENTRY.format("app", "forge").replace("private", "public"))
        self.assertEqual(homes.ByHome(there, Forge(), public, "acme").repo("acme", "app")["visibility"], "public")

    def test_the_same_plan_wherever_a_repository_lives(self):
        """The planner's own code and inputs: `app` answered from the forge gives the plan GitHub's answers give."""
        before = planner.build_plan(fx.cfg(), busy(), NOW, 2, ())
        there, here = busy(), as_forge(busy())
        gh = homes.ByHome(NeverAsked(there, "app"), here, registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        after = planner.build_plan(fx.cfg(), readonce.Remembered(gh), NOW, 2, ())
        self.assertEqual(json.dumps(after, sort_keys=True), json.dumps(before, sort_keys=True))
        self.assertTrue(any(a.get("repo") == "app" for a in after["actions"]))
        # As the Plan asks it (scripts/plan.py): with the batch in front, for the one on the forge alone.
        there, here = busy(), as_forge(busy())
        front = batchreads.OnForge(homes.ByHome(NeverAsked(there, "app"), here, registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG),
                                   fx.ORG, {"ready": "agent-ready", "working": "agent-working"})
        batched = planner.build_plan(fx.cfg(), readonce.Remembered(front), NOW, 2, ())
        self.assertEqual(json.dumps(batched, sort_keys=True), json.dumps(before, sort_keys=True))
        self.assertGreater(front.answered, 0)
        self.assertEqual(set(front._open), {"app"})

    def test_a_forge_that_is_away_holds_its_own_alone(self):
        def away(*_args, **_kwargs):
            raise ForgeError(0, "app", "no answer")
        here = as_forge(busy(), open_items=away)
        gh = homes.ByHome(NeverAsked(busy(), "app"), here, registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        plan = planner.build_plan(fx.cfg(), gh, NOW, 2, ())
        self.assertEqual({a["repo"] for a in plan["actions"] if a.get("repo") in ("app", "web")}, {"web"})
        self.assertTrue(any("app: could not list issues" in line for line in plan["warnings"]))

    def test_one_whose_tickets_are_still_being_moved_says_so(self):
        def moving(*_args, **_kwargs):
            origins.Origins("app", [{"number": 100001}], None)
        gh = homes.ByHome(NeverAsked(busy(), "app"), as_forge(busy(), open_items=moving), registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        plan = planner.build_plan(fx.cfg(), gh, NOW, 2, ())
        self.assertEqual({a["repo"] for a in plan["actions"] if a.get("repo") in ("app", "web")}, {"web"})
        self.assertIn("app: its tickets are being moved to the lab's forge, 1 are there so far; nothing is started from them until all are there", plan["warnings"])

    def test_one_the_forge_does_not_describe_is_not_planned_by_githubs_word(self):
        def away(*_args):
            raise ForgeError(0, "app", "no answer")
        gh = homes.ByHome(NeverAsked(busy(), "app"), as_forge(busy(), repo=away), registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        plan = planner.build_plan(fx.cfg(), gh, NOW, 2, ())
        self.assertEqual({a["repo"] for a in plan["actions"] if a.get("repo") in ("app", "web")}, {"web"})

    def test_a_retired_workflow_of_the_forge_no_longer_counts(self):
        runs = [{"path": f"{folder}/{name}.yml", "check_suite_id": n} for n, (folder, name) in enumerate(((".forgejo/workflows", "ci"), (".forgejo/workflows", "old"), (".gitea/workflows", "old")))]
        checks, kept = planner._in_scope([{"name": "x", "check_suite": {"id": n}} for n in range(3)], runs, planner.CheckScope({".forgejo/workflows/ci.yml"}))
        self.assertEqual((len(checks), [run["check_suite_id"] for run in kept]), (1, [0]))

    def test_the_search_has_both(self):
        def pull(number, **more):
            return {"number": number, "title": "x", "body": "", "state": "closed", "merged_at": "2026-12-20T00:00:00Z", "created_at": "2026-12-19T00:00:00Z", "user": {"login": BOT}, **more}
        rows = [pull(100001, title="ticket 7 done"), pull(100002, body="for bromi-7", merged_at="2026-01-01T00:00:00Z"), pull(100003), pull(100004, title="ticket 7", state="open", merged_at=None)]
        there = mock.Mock()
        hit = lambda repo, number: {"number": number, "repository_url": f"https://api.github.com/repos/acme/{repo}", "pull_request": {"merged_at": "2026-12-20T00:00:00Z"}}  # noqa: E731
        there.paginate.return_value, there.get.return_value = [hit("app", 3), hit("web", 4)], {"items": [hit("web", 4)]}
        gh = homes.ByHome(there, mock.Mock(_all_pulls=lambda *_: rows), registry(app="forge", web="github"), "acme")
        found = gh.paginate("/search/issues", {"q": "org:acme is:pr is:merged merged:>=2026-12-01 ticket 7"}, key="items", max_pages=2)
        self.assertEqual([(r["repository_url"].rsplit("/", 1)[1], r["number"]) for r in found], [("app", 3), ("web", 4), ("app", 100001)])
        found = gh.paginate("/search/issues", {"q": "org:acme is:pr is:open ticket 7"})
        self.assertEqual([r["number"] for r in found], [4, 100004], "an open one left on GitHub is not the change")
        found = gh.get("/search/issues", q='org:acme is:pr is:merged merged:>=2026-12-01 author:app/other "ticket 7"')
        self.assertEqual([r["number"] for r in found["items"]], [4])
        for odd in ("org:acme is:pr ticket 7", "org:acme is:pr is:open", "org:acme is:pr is:open two words"):
            with self.assertRaises(ForgeError, msg=odd):
                gh.paginate("/search/issues", {"q": odd})

    def test_a_search_github_does_not_answer_has_the_forge_s_alone(self):
        """For the Plan's three searches, in a run on the forge; a refusal of GitHub's, and an error of the forge's, leave them with nothing, as ever."""
        rows = [{"number": 100001, "title": "ACME-7: done", "body": "Also settles: app#9", "state": "closed", "merged_at": "2099-01-01T00:00:00Z", "created_at": "2026-12-01T00:00:00Z",
                 "updated_at": "2026-12-19T00:00:00Z", "user": {"login": BOT}}]
        cfg = fx.cfg()

        def searched(error, place="forge", pulls=lambda *_: rows):
            there = mock.Mock(silent="", exhausted=None)
            there.get.side_effect = there.paginate.side_effect = error
            gh = homes.ByHome(there, mock.Mock(_all_pulls=pulls), registry(app="forge", web="github"), fx.ORG)
            one = planner._Planner(cfg, gh, NOW, 2, ())
            with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}):
                found = one.groom_pulls(["ACME"]), one.keep_evidence_pulls({"title": "something done"})
                with mock.patch.object(one, "coordinator_cards", return_value=[{"card": "app#9"}]), mock.patch.object(one, "keep_cards", return_value=[]), \
                        mock.patch.object(planner.keeper, "settles_refs", side_effect=lambda body: one.warnings.append(f"read: {body}") or []):
                    one.included = [{"name": "app"}]
                    one.keep_settles()
            return [[p["number"] for p in found[0]["ACME"]] if "ACME" in found[0] else None, [p["number"] for p in found[1]]], one.warnings

        numbers, said = searched(GitHubError(0, "GET", "search/issues", "timed out"))
        self.assertEqual(numbers, [[100001], [100001]])
        self.assertEqual(said, ["merged pull requests naming ACME could not be searched (0); no item is closed as done this tick, but by the forge's",
                                "merged pull requests could not be searched (0); the keeper reads its cards with the forge's alone this tick",
                                'the ghosts\' merged pull requests could not be searched for "Also settles" (0); next tick, but for the forge\'s', "read: Also settles: app#9"])

        def broken(*_args):
            raise ForgeError(0, "pulls", "no answer")
        for error, more in ((GitHubError(403, "GET", "search/issues", "Bad credentials"), {}), (github.RateLimited(403, "GET", "search/issues", "limit", 1.0), {}),
                            (GitHubError(0, "GET", "x", "timed out"), {"place": ""}), (GitHubError(0, "GET", "x", "timed out"), {"pulls": broken}), (ForgeError(0, "x", "no answer"), {})):
            numbers, said = searched(error, **more)
            self.assertEqual((numbers, len(said)), ([None, []], 3), error)

    def test_a_text_nobody_saw_changed_is_told_once(self):
        def edits(*_args):
            raise Unseen("p", "an edit of it was not seen", "app", 100001, None, "d" * 64)
        route = mock.Mock()
        gh = homes.ByHome(None, as_forge(FakeGitHub(), issue_edits=edits, issue_trust=edits), registry(app="forge"), "acme", route)
        gh._gh = FakeGitHub()
        for read in (gh.issue_edits, gh.issue_trust, gh.issue_edits):
            with self.assertRaises(Unseen), mock.patch("builtins.print"):
                read("acme", "app", 100001)
        route.unseen.assert_called_once_with("app", 100001, None, "d" * 64)


class ARunOnTheForge(unittest.TestCase):
    """It needs no token of GitHub's for a repository that lives there, and the one its runner gives it is the forge's own."""

    def client(self, token, place="forge"):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place, "GH_TOKEN": token}):
            return runtime.github_from_env("GH_TOKEN")

    def test_the_forges_own_token_is_never_sent_to_github(self):
        for token in ("", "3f" * 20, "v2.local.x"):
            gh = self.client(token)
            with mock.patch.object(github.GitHub, "_attempts", side_effect=AssertionError("sent")):
                for call in (lambda: gh.pull("acme", "app", 1), lambda: gh.comment("acme", "app", 1, "x"), lambda: gh.job_log_tail("acme", "app", 1, 9), lambda: gh.get("rate_limit"),
                             lambda: gh.issue_trust("acme", "app", 1)):
                    with self.assertRaisesRegex(github.GitHubError, "no GitHub token in GH_TOKEN"):
                        call()
            self.assertFalse(token and token in str(vars(gh)), "it doesn't even hold it")
        for token in ("ghs_abc123", "github_pat_11ABC", "ghp_abc"):
            self.assertIs(type(self.client(token)), github.GitHub)
        self.assertIs(type(self.client("3f" * 20, place="")), github.GitHub, "on GitHub nothing changes")

    def test_it_reads_its_own_repository_all_the_same(self):
        forge = mock.Mock(spec=ForgeChecks)
        forge.issue.return_value = {"number": 100001}
        gh = homes.ByHome(self.client(""), forge, registry(app="forge", web="github"), "acme")
        self.assertEqual(gh.issue("acme", "app", 100001), {"number": 100001})
        with self.assertRaises(github.GitHubError):
            gh.issue("acme", "web", 7)


class ARunsPass(unittest.TestCase):
    """`by_pass`: a job without an identity, and a broker it asks with its run's pass."""

    def setUp(self):
        self.asked = asked = []

        class Broker(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                asked.append((self.path, self.headers["Authorization"], body))
                found = {"/v1/forge/log": {"state": "log", "text": "the end", "cut": True, "size": 9_000}, "/v1/forge/issue": {"answer": {"id": 5}},
                         "/v1/forge/read": {"schema": 1, "status": 404, "total": "", "answer": None}}[self.path]
                raw = json.dumps(found).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Broker)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        folder = tempfile.TemporaryDirectory()
        self.file = os.path.join(folder.name, "pass")
        environ = mock.patch.dict(os.environ, {"AGENT_BROKER_URL": f"http://127.0.0.1:{server.server_port}", "FORGE_READ_PASS_FILE": self.file, "GITHUB_RUN_ID": "7", "GITHUB_REPOSITORY_OWNER": fx.ORG})
        environ.start()
        for undo in (folder.cleanup, server.server_close, server.shutdown, environ.stop):
            self.addCleanup(undo)

    def client(self, text="p" * 43, **more):
        with open(self.file, "w", encoding="ascii") as handle:
            handle.write(text)
        return homes.by_pass(NeverAsked(FakeGitHub(), "app"), fx.cfg(), registry=registry(app="forge"), **more)

    def test_every_ask_carries_the_pass_and_nothing_else_does(self):
        gh = self.client(writes=True)
        self.assertEqual(gh.job_log_tail(fx.ORG, "app", 12, 100), "the end")
        with self.assertRaisesRegex(ForgeError, "not whole"):        # (the broker says it cut this one)
            gh._there().job_said(fx.ORG, "app", 12)
        self.assertEqual(gh.comment(fx.ORG, "app", 100001, "x")["id"], 5)
        with self.assertRaises(ForgeError):
            gh.issue(fx.ORG, "app", 100001)
        self.assertEqual({bearer for _path, bearer, _body in self.asked}, {"Bearer " + "p" * 43})
        self.assertEqual({path for path, _bearer, _body in self.asked}, {"/v1/forge/log", "/v1/forge/issue", "/v1/forge/read"})

    def test_a_job_that_was_given_no_pass_is_told_so_as_a_warning(self):
        """Scheduled jobs at GitHub get none: an error there was read as the cause of whatever failed after it (2026-12-27)."""
        with contextlib.redirect_stdout(io.StringIO()) as said:
            gh = self.client(text="")
        self.assertIn("::warning::The repositories on the lab forge can't be read: this job has no pass for it", said.getvalue())
        self.assertNotIn("::error::", said.getvalue())
        with self.assertRaises(ForgeError):
            gh.issue(fx.ORG, "app", 100001)

    def test_a_pass_to_read_with_writes_nothing(self):
        with self.assertRaises(ForgeError):
            self.client().comment(fx.ORG, "app", 100001, "x")
        self.assertEqual(self.asked, [])

    def test_without_one_nobody_is_asked(self):
        for text in ("", "short"):
            gh = self.client(text, writes=True)
            for ask in (lambda: gh.issue(fx.ORG, "app", 100001), lambda: gh.job_log_tail(fx.ORG, "app", 12, 100), lambda: gh.comment(fx.ORG, "app", 100001, "x")):
                with self.assertRaises(github.GitHubError) as refused:
                    ask()
                self.assertTrue("FORGE_READ_PASS_FILE" in str(refused.exception) or "would write" in str(refused.exception), str(refused.exception))
        self.assertEqual(self.asked, [])

    def test_nothing_is_in_front_while_nothing_has_moved(self):
        gh = object()
        self.assertIs(homes.by_pass(gh, fx.cfg(), registry=registry(app="github")), gh)


class TheControlRepository(unittest.TestCase):
    """Its code has moved; the engine runs on GitHub (agentlib/moved.py)."""

    def client(self, home="forge", **where):
        def side(name):
            return mock.Mock(spec=GitHub, **{f"{method}.return_value": name for method in dir(GitHub) if not method.startswith("_") and callable(getattr(GitHub, method))})
        gh = homes.by_home(side("github"), fx.cfg(), registry=registry(**{fx.CONTROL: home}, app="forge", **where))
        gh._forge = side("forge")
        gh._forge.comments_many.side_effect = lambda owner, wanted: {key: "forge" for key in wanted}
        gh._gh.is_record.side_effect = lambda number: number == 12
        gh._gh.comments_many.side_effect = lambda owner, wanted: {key: "github" for key in wanted}
        return gh

    RECORDS = (("comments", 12), ("comment", 12, "x"), ("issue", 12), ("issue_history", 12), ("update_issue", 12, "b"), ("workflow_runs",), ("workflow_run", 5), ("workflow_runs_since", "schedule.yml", "x"),
               ("run_jobs", 5), ("run_artifacts", 5), ("artifact_zip", 5, 9), ("refresh_workflow_run", 5), ("unfinished_runs", "work.yml"), ("cancel_run", 5), ("dispatch", "work.yml", "main", {}), ("state_list", "agent-state"), ("issues", "schedule:doctor"),
               ("labelled_issues_graphql", "digest"), ("create_issue", "t", "b", ["digest", "schedule:x"]), ("ensure_label", "desk-call", "x", "y"), ("update_comment", 3_600_000_000, "x"))
    TICKETS = (("issue", 34), ("comments", 34), ("comments", 100007), ("issue", 100007), ("issue_events", 100007), ("issues", "agent-ready"), ("open_items",), ("repo_comments", "x"), ("branch_sha", "main"), ("file_text", "a", "main"),
               ("check_runs", SHA), ("runs_for_sha", SHA), ("open_pulls",), ("pull", 100008), ("labelled_issue_numbers_graphql", "agent-ready"))

    def test_records_and_runs_are_read_where_the_engine_runs_and_the_rest_at_its_home(self):
        gh = self.client()
        for where, calls in (("github", self.RECORDS), ("forge", self.TICKETS)):
            for name, *args in calls:
                self.assertEqual(getattr(gh, name)(fx.ORG, fx.CONTROL, *args), where, name)
        self.assertEqual(gh.issues(fx.ORG, fx.CONTROL, labels="agent-state,x", state="all"), "github")
        self.assertEqual(gh.comments_many(fx.ORG, [(fx.CONTROL, 12), (fx.CONTROL, 100007), ("app", 12)]), {(fx.CONTROL, 12): "github", (fx.CONTROL, 100007): "forge", ("app", 12): "forge"})
        at = f"repos/{fx.ORG}/{fx.CONTROL}"
        for ask in (lambda: gh.get(f"{at}/actions/runs?status=completed"), lambda: gh.get(f"{at}/issues/comments/5"), lambda: gh.get(f"{at}/issues/12"), lambda: gh.paginate(f"{at}/issues", {"labels": "agent-state"}),
                    lambda: gh.paginate(f"{at}/issues?labels=digest"), lambda: gh.request("POST", f"{at}/issues", body={"labels": ["digest"]})):
            self.assertEqual(ask(), "github")
        for ask in (lambda: gh.get(f"{at}/contents/x"), lambda: gh.paginate(f"{at}/issues", {"state": "open"}), lambda: gh.request("POST", f"{at}/issues", body={"labels": ["agent-filed"]}),
                    lambda: gh.create_issue(fx.ORG, fx.CONTROL, "t", "b", ["agent-filed"]), lambda: gh.merge(fx.ORG, fx.CONTROL, 100008, SHA, "squash"), lambda: gh.comment(fx.ORG, "app", 12, "x")):
            with self.assertRaises(ForgeError):
                ask()

    def test_records_are_read_when_the_forge_says_nothing_or_may_not_be_asked(self):
        """Agents' own move, Dec 28, 2026: a scheduled job at GitHub has no pass for the forge, and once it had listed the
        repositories it read no digest and no ledger either, which are still at GitHub. The same after any answer that didn't come."""
        rows = [dict(fx.repo(name), id=9) for name in (fx.CONTROL, "app")]
        for forge, known in ((homes.NoPass(0, "", "this job has no pass for it"), True), (ForgeError(503, "", "no answer"), False)):
            gh = self.client()
            gh._forge = forge
            gh._gh.org_repos.side_effect = lambda org: [dict(row) for row in rows]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual([r["name"] for r in homes.org_repos(gh, fx.ORG)], [fx.CONTROL, "app"])
            for name, *args in self.RECORDS:
                self.assertEqual(getattr(gh, name)(fx.ORG, fx.CONTROL, *args), "github", name)
            for repo, name, *args in (*((fx.CONTROL, *call) for call in self.TICKETS), ("app", "comments", 12)):
                with self.assertRaises(ForgeError, msg=name) as said:
                    getattr(gh, name)(fx.ORG, repo, *args)
                self.assertIs(said.exception, forge, "why it can't be read, never an empty answer")
            for repo in (fx.CONTROL, "app"):
                if known:
                    self.assertTrue(homes.on_forge(gh, repo))
                else:
                    with self.assertRaises(ForgeError):
                        homes.on_forge(gh, repo)

    def test_either_side_by_name(self):
        gh = self.client()
        self.assertEqual(homes.engine_side(gh).job_log_tail(fx.ORG, fx.CONTROL, 5, 9), "github")
        self.assertEqual(homes.code_side(gh).workflow_runs(fx.ORG, fx.CONTROL), "forge")
        self.assertEqual(gh.over(gh._gh).workflow_runs(fx.ORG, fx.CONTROL), "github", "the Plan's client in front of it")
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            self.assertIs(homes.engine_side(gh), gh)
            self.assertEqual(gh.workflow_runs(fx.ORG, fx.CONTROL), "forge")
        plain = FakeGitHub()
        self.assertIs(homes.engine_side(homes.code_side(plain)), plain)

    def test_a_projects_file_that_does_not_load_leaves_the_records(self):
        gh = self.client()
        gh._registry = None
        self.assertEqual(gh.comments(fx.ORG, fx.CONTROL, 12), "github")
        for repo, name in ((fx.CONTROL, "open_pulls"), ("app", "comments")):
            with self.assertRaises(ForgeError):
                getattr(gh, name)(fx.ORG, repo)

    def test_the_plan_is_the_same_wherever_its_own_code_lives(self):
        gh, plans = busy(), []
        for home in ("github", "forge"):
            client = homes.by_home(NeverAsked(gh, "app"), fx.cfg(), registry=registry(app="forge", web="github", **{fx.CONTROL: home}))
            client._forge = as_forge(copy.deepcopy(gh))
            client._gh.org_repos = lambda org: list(gh.org_repos(org))
            plan = planner.build_plan(fx.cfg(), client, NOW, 2, ())
            plans.append({key: plan[key] for key in ("actions", "waiting", "warnings")})
        self.assertTrue(plans[0]["actions"])
        self.assertEqual(plans[0], plans[1])


class TheEnginesRecordsThere(unittest.TestCase):
    """The engine's one account on the forge has GitHub's name for its records, in a job that runs there (agentlib/forgetickets.py)."""

    def client(self, place, end=True):
        """`end`: its tickets from before the move are all here."""
        came = lambda _route, _repo: ([], {"count": 0, "digest": origins.digest_of([]), "at": "2026-12-22T06:00:00Z", "old": {name: [] for name in origins.BECAME}, "twice": []} if end else None)  # noqa: E731
        cfg = dataclasses.replace(fx.cfg(), sessions_forge_people={3: BOT})
        state = {"id": 21, "name": cfg.label("state"), "url": f"http://f/api/v1/orgs/{cfg.org}/labels/21"}
        given = {"id": 1, "type": "label", "label": state, "user": {"login": "forge-engine", "id": 3}, "body": "1", "created_at": "2026-12-22T07:00:00Z"}
        row = {"id": 1, "number": 100001, "title": "Shift doctor", "body": self.body, "state": "open", "comments": 0, "labels": [state],
               "user": {"login": "forge-engine", "id": 3}, "pull_request": None, "created_at": "2026-12-22T07:00:00Z", "updated_at": "2026-12-22T07:00:00Z", "closed_at": None,
               "repository": {"full_name": f"{cfg.org}/{cfg.control_repo}"}}
        ask = lambda _route, path, _params: (200, {"x-total-count": "1"}, json.dumps([row] if path.endswith("/issues") else [given] if path.endswith("/timeline") else {"full_name": f"{cfg.org}/{cfg.control_repo}", "default_branch": "main"}).encode())  # noqa: E731
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place, "AGENT_BROKER_URL": "http://broker.example:8080"}), mock.patch.object(homes.Route, "ask", ask), mock.patch.object(homes.Route, "origins", came):
            gh = homes.by_home(FakeGitHub(), cfg, lambda _broker: "t", registry(**{cfg.control_repo: "forge"}))
            return cfg, gh._forge.state_list(cfg.org, cfg.control_repo, cfg.label("state"))

    def test_a_job_on_the_forge_finds_the_record_it_made(self):
        cfg, listed = self.client("forge")
        gh = mock.Mock(spec=["state_list"], state_list=lambda *_args: listed)
        self.assertEqual([i["title"] for i in runtime.state_issues(gh, cfg, titles=("Shift doctor",))], ["Shift doctor"])

    def test_it_is_found_while_the_tickets_are_still_coming(self):
        """The engine keeps its ledgers meanwhile; a ticket is not read, whatever labels the move put on it."""
        cfg, listed = self.client("forge", end=False)
        self.assertEqual([(i["title"], i["user"]["login"]) for i in listed], [("Shift doctor", moved.OURS)])
        self.body = origins.opening(5, "someone", "2026-12-01T00:00:00Z") + "Please look."
        with self.assertRaises(origins.Moving):
            self.client("forge", end=False)
        self.assertEqual([i["user"]["login"] for i in self.client("forge")[1]], [cfg.bot_login], "and never one of the engine's records")

    body = "state"

    def test_none_is_made_over_one_that_lost_its_label(self):
        cfg, made = fx.cfg(), mock.Mock()

        def titled(lost, place="forge", home=True):
            gh = mock.Mock(spec=["state_list", "labelled_issues_graphql", "lives_on_forge", "lost_record", "create_issue"], state_list=lambda *_args: [],
                           labelled_issues_graphql=lambda *_args: [], lives_on_forge=lambda _repo: home, lost_record=mock.Mock(return_value=lost), create_issue=made)
            with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}):
                runtime.titled_issue(gh, cfg, "Shift doctor", "new")
            return gh.lost_record.call_count
        made.return_value = {"number": 100002}
        with self.assertRaisesRegex(github.GitHubError, r"#100001 \"Shift doctor\" is the engine's own, but its label .* is gone"):
            titled(100001)
        made.assert_not_called()
        self.assertEqual((titled(None), made.call_count), (1, 1), "none is lost: the first one is made")
        self.assertEqual((titled(100001, place=""), titled(100001, home=False)), (0, 0), "asked in a job on the forge about a repository there, and never else")

    def test_a_job_on_github_reads_there_as_ever(self):
        cfg, listed = self.client("")
        self.assertEqual([i["user"]["login"] for i in listed], [cfg.bot_login])


class ThePlanner(unittest.TestCase):
    """What the planner makes of the forge's own answers."""

    def plan(self, gh, **more):
        client = homes.ByHome(NeverAsked(busy(), "app"), as_forge(gh, **more), registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        client._gh.org_repos = lambda org: [r for r in gh.org_repos(org)]
        plan = planner.build_plan(fx.cfg(), client, NOW, 2, ())
        return {a["type"] for a in plan["actions"] if a.get("repo") == "app" and 1 in (a.get("number"), a.get("issue"))}, {w["number"]: w["kind"] for w in plan["waiting"] if w.get("repo") == "app"}, plan

    def one(self, **more):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 1, **more)
        return gh

    def test_an_edit_nobody_saw_holds_it_and_a_forge_that_is_away_does_not(self):
        def unseen(*_args):
            raise Unseen("p", "an edit of it was not seen", "app", 1, None, "d" * 64)

        def away(*_args):
            raise ForgeError(0, "p", "no answer")
        def nobody(*_args):
            return [{"at": fx.ago(minutes=1), "editor": "nobody-seen@forge", "deleted_at": None}]

        def stranger(*_args):
            return nobody() + [{"at": fx.ago(minutes=1), "editor": "stranger", "deleted_at": None}]
        with mock.patch("builtins.print"):
            for edits in (unseen, nobody):
                did, held, _ = self.plan(self.one(), issue_edits=edits)
                self.assertEqual((did, held[1]), (set(), "not-told"), "it waits, and nothing is said on it")
        self.assertEqual(self.plan(self.one(), issue_edits=stranger)[0], {"stuck"}, "somebody known, and not to be trusted")
        did, _held, plan = self.plan(self.one(), issue_edits=away)
        self.assertEqual(did, set())
        self.assertTrue(any("app#1" in line for line in plan["warnings"]))

    def test_somebody_elses_text_needs_the_labels_own_record(self):
        self.assertIn("work", self.plan(self.one(user="stranger"))[0])
        self.assertEqual(self.plan(self.one(user="stranger", labeled_at=fx.ago(hours=2)), seen=False)[1][1], "not-told")
        did, held, _ = self.plan(self.one(user="stranger", labeled_at=fx.ago(minutes=3)), seen=False)
        self.assertEqual((did, held[1]), (set(), "queued"))
        self.assertIn("work", self.plan(self.one(), seen=False)[0], "a member's own ticket")

    def test_one_the_lane_closed_starts_again(self):
        said = "Not landed, and closed: it conflicts.\n\n<!-- forge-main {\"head\": \"%s\", \"op\": \"closed\", \"why\": \"x\"} -->"
        lane = mergequeue.FORGE_LANE
        for login, head, closes, starts in (("forge-queue", SHA, [lane], True), ("forge-queue", "b" * 40, [lane], True), ("forge-queue", SHA, ["alice", lane], True), ("forge-queue", SHA, [lane, "alice"], False),
                                            ("forge-queue", SHA, [lane, ""], False), ("forge-queue", SHA, [], False), ("forge-queue@forge", SHA, [lane], False), ("edited", SHA, [lane], False)):
            gh = self.one(labeled_at=fx.ago(hours=3))
            gh.branch_pulls[("app", "agent/issue-1")] = [{"number": 60, "state": "closed", "closed_at": fx.ago(hours=1), "merged_at": None, "user": {"login": BOT}, "created_at": fx.ago(hours=2),
                                                          "head": {"ref": "agent/issue-1", "sha": SHA, "repo": {"full_name": f"{fx.ORG}/app"}}}]
            gh.opt_comments[("app", 60)] = [{"id": 1, "author": login.replace("edited", "forge-queue"), "editors": ["writer@forge"] if login == "edited" else [], "body": said % head,
                                             "created_at": fx.ago(hours=1)}]
            gh.events[("app", 60)] = [{"event": "closed" if who else "reopened", "actor": {"login": who or "alice"}, "created_at": fx.ago(hours=1)} for who in closes]
            did, held, _ = self.plan(gh)
            self.assertEqual(("work" in did, held.get(1) == "has-pr"), (starts, not starts), (login, head[:3], closes))

    def test_a_pull_requests_one_run_decides_its_next_step(self):
        """On the forge a pull request's head has the run of the event `pull_request` alone, and that one the planner goes by. The run on
        the merge lane's candidate is of another commit: the lane reads that, and closes what is red there twice (the test above)."""
        def one(checks, **more):
            gh = self.one(labels=("agent-ready",), labeled_at=fx.ago(hours=3))
            gh.items["app"].append(fx.pr_item(60, ("agent",), BOT))
            gh.pulls[("app", 60)] = {**fx.pull(60, 1, created=fx.ago(hours=2)), **more}
            gh.branch_pulls[("app", "agent/issue-1")] = [gh.pulls[("app", 60)]]
            gh.checks[("app", SHA)], gh.checks[("app", "main")] = checks, [fx.check("lab-pull / test (push)")]
            return gh
        name = "lab-pull / test (pull_request)"
        did, held, plan = self.plan(one([fx.check(name, conclusion="failure")]))
        (fix,) = [a for a in plan["actions"] if a["type"] == "work"]
        self.assertEqual((fix["mode"], fix["pr"], fix["reason"]), ("fix", 60, "checks"))
        self.assertIn(name, fix["why"])
        self.assertEqual(self.plan(one([fx.check(name, status="in_progress", conclusion=None)]))[1][60], "checks")
        self.assertEqual([a["type"] for a in self.plan(one([fx.check(name)]))[2]["actions"]], ["review"])
        # No run: it waits, whatever its age, and is never taken for green. After ten minutes the wait says that the runs are missing.
        for age, words in ((5, "no checks yet"), (15, "not treating that as green")):
            gh = one([], created_at=fx.ago(minutes=age))
            gh.commits = {("app", SHA): {"commit": {"committer": {"date": fx.ago(minutes=age)}}}}
            did, held, plan = self.plan(gh)
            self.assertEqual((did, held[60]), (set(), "checks"))
            self.assertTrue(any(words in w["why"] for w in plan["waiting"]), [w["why"] for w in plan["waiting"]])

    def test_the_lanes_note(self):
        note = {"author": "forge-queue", "editors": ["forge-queue"], "body": "x\n<!-- forge-main {\"head\": \"a\", \"op\": \"closed\"} -->\n"}
        self.assertEqual(mergequeue.forge_note(note), ("a", "it said no reason"))
        self.assertEqual(mergequeue.forge_note({**note, "body": "<!-- forge-main {\"head\": \"a\", \"op\": \"closed\", \"why\": \"it conflicts\"} -->"}), ("a", "it conflicts"))
        for body in (note["body"] + "more", "<!-- forge-main {\"op\": \"closed\"} -->", "<!-- forge-main {\"head\": \"a\", \"op\": \"landed\"} -->", "<!-- forge-main {x} -->"):
            self.assertIsNone(mergequeue.forge_note({**note, "body": body}), body)


class Route(unittest.TestCase):
    def route(self, *answers):
        self.sent, tokens, left = [], iter(range(100)), list(answers)

        def answer(request, **_more):
            self.sent.append((request.full_url, json.loads(request.data), request.headers["Authorization"]))
            found = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(found, Exception):
                raise found
            return found
        return forgeroute.Route("http://broker:8080", identity=lambda: f"t{next(tokens)}", answer=answer, sleep=lambda _s: None)

    def test_one_read(self):
        route = self.route((200, {"schema": 1, "status": 200, "total": "7", "answer": [1]}))
        self.assertEqual(route.ask("repos/acme/app/pulls", {"page": 1}), (200, {"X-Total-Count": "7"}, b"[1]"))
        self.assertEqual(self.sent, [("http://broker:8080/v1/forge/read", {"schema": 1, "path": "repos/acme/app/pulls", "params": {"page": 1}}, "Bearer t0")])
        self.assertEqual(self.route((200, {"schema": 1, "status": 404, "total": "", "answer": None})).ask("x", {}), (404, {}, b"null"))
        for odd in ((200, {}), (200, {"schema": 1, "status": "200", "total": "", "answer": 1}), (200, {"schema": 1, "status": 200, "total": ""}), (403, {"error": "forbidden"})):
            with self.assertRaises(OSError):
                self.route(odd).ask("x", {})

    def test_a_new_token_each_time_and_an_end_to_asking(self):
        good = (200, {"schema": 1, "status": 200, "total": "", "answer": {}})
        route = self.route((503, {"error": "unavailable"}), OSError("away"), good)
        route.ask("x", {})
        self.assertEqual([bearer for _url, _body, bearer in self.sent], ["Bearer t0", "Bearer t1", "Bearer t2"])
        route = self.route((503, {}))
        for _ in range(9):
            with self.assertRaises(forgeroute.Failed):
                route.ask("x", {})
        self.assertEqual(len(self.sent), forgeroute.TRIES * forgeroute.DOWN_AFTER)
        route = self.route((400, {"error": "bad_request"}))
        for _ in range(9):
            with self.assertRaises(forgeroute.Failed):
                route.ask("x", {})
        self.assertEqual(len(self.sent), 9, "a refusal is an answer, and is not asked again")

    def test_the_edits_page_by_page(self):
        row = {"number": 100001, "comment": None}
        route = self.route((200, {"schema": 1, "texts": [row], "next": 4}), (200, {"schema": 1, "texts": [row], "next": None}))
        self.assertEqual(len(route.edits("app", 100001)), 2)
        self.assertEqual([body.get("after") for _u, body, _t in self.sent], [None, 4])
        for odd in ({"texts": [{"number": 2}], "next": None}, {"texts": [row]}, {"texts": "x", "next": None}, {"texts": [], "next": "4"}):
            with self.assertRaises(forgeroute.Failed):
                self.route((200, {"schema": 1, **odd})).edits("app", 100001)
        self.assertTrue(self.route((200, {"schema": 1, "result": "kept"})).unseen("app", 100001, None, "d" * 64))
        self.assertEqual(self.sent[0][1]["comment"], 0)
        self.assertFalse(self.route((403, {})).unseen("app", 100001, 5, "d" * 64))

    def test_the_tickets_from_before_a_move(self):
        row, end = {"number": 100001}, {"count": 2}
        route = self.route((200, {"schema": 1, "rows": [row], "next": 100001, "end": end}), (200, {"schema": 1, "rows": [row], "next": None, "end": end}))
        self.assertEqual(route.origins("app"), ([row, row], end))
        self.assertEqual([body.get("after") for _u, body, _t in self.sent], [None, 100001])
        self.assertEqual(self.route((200, {"schema": 1, "rows": [], "next": None, "end": None})).origins("app"), ([], None))
        for odd in ({"rows": [], "next": None}, {"rows": [], "end": None}, {"rows": [1], "next": None, "end": None}, {"rows": [], "next": "4", "end": None}, {"rows": [], "next": None, "end": "yes"}):
            with self.assertRaises(forgeroute.Failed):
                self.route((200, {"schema": 1, **odd})).origins("app")
        self.assertEqual(self.route((200, {"schema": 1, "result": "ended"})).keep_origin("keep", {"repo": "app"}), "ended")
        self.assertEqual(self.sent[0][:2], ("http://broker:8080/v1/sessions/forge/origins/keep", {"schema": 1, "repo": "app"}))
        with self.assertRaises(forgeroute.Failed):
            self.route((200, {"schema": 1})).keep_origin("end", {})


class Settings(unittest.TestCase):
    def test_who_an_account_there_is_here(self):
        with_people = lambda text: config.parse(fx.BUSINESS + f"\nsessions:\n  forge:\n    people:\n{text}")  # noqa: E731
        self.assertEqual(config.parse(fx.BUSINESS).sessions_forge_people, {})
        self.assertEqual(with_people("      nick: 3\n      acme-agents: 4\n").sessions_forge_people, {3: "nick", 4: "acme-agents"})
        for bad in ("      nick: 3\n      bob: 3\n", "      nick: 0\n", "      nick: x\n", "      nick: 3\n      Nick: 4\n", "      ni_ck: 3\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                with_people(bad)

    def test_an_app_can_be_named_there_as_the_docs_say(self):
        """`[bot]` in a key: without it neither the engine nor the merge line could be told from a stranger on the forge."""
        text = "\nsessions:\n  forge:\n    people:\n      %s: 3\n      forge-queue[bot]: 4\n      nick: 5\n" % BOT
        self.assertEqual(config.parse(fx.BUSINESS + text).sessions_forge_people, {3: BOT, 4: "forge-queue[bot]", 5: "nick"})
        for odd in ("name[x]", "[bot]", "a[bot]b", "a[bot][bot]"):
            with self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS + f"\nsessions:\n  forge:\n    people:\n      {odd}: 3\n")


if __name__ == "__main__":
    unittest.main()
