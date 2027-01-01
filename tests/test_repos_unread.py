"""A planning round on the lab's forge that GitHub doesn't answer: a repository that still lives at GitHub is unread, never gone
(agentlib/homes.py `unread`, planner.py `load_repos`).

Run: python3 -m unittest discover -s tests -p test_repos_unread.py -v
"""
import contextlib
import io
import os
import sys
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402
import doctor as doctor_steps  # noqa: E402
import test_event_tickets as events  # noqa: E402
import test_keeper as keeper  # noqa: E402
import test_lead_tick as lead  # noqa: E402
import test_plane as plane  # noqa: E402
from agentlib import doctor, github, homes, projects, readonce  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

ENTRY = "  {}:\n    status: active\n    about: \"One of the business's repositories.\"\n    visibility: {}\n    healthy: [ci-green]\n    home: {}\n{}"


def registry(**homes_of) -> projects.Registry:
    """{name: (home, number, visibility)}"""
    return projects.parse("projects:\n" + "".join(
        ENTRY.format(name, seen, home, f"    github_id: {number}\n" if number else "") for name, (home, number, seen) in homes_of.items()))


class Silent:
    """GitHub, when nobody answers there; `heard`: what it was asked of a repository."""

    def __init__(self, gh, lists=False):
        self._real, self._lists, self.heard, self.silent, self.error = gh, lists, [], "", (0, "timed out")

    def __getattr__(self, name):
        real = getattr(self._real, name)
        if not callable(real) or (name == "org_repos" and self._lists):
            return real

        def asked(*args, **_kwargs):
            self.heard.append((name, *args[1:2]))
            raise GitHubError(self.error[0], "GET", name, self.error[1])
        return asked


class Round:
    """The tests of another file's class, in a round without GitHub: `app` and the control repository live on the forge."""
    AT_GITHUB = {"site": ("github", 71, "private")}

    def away(self, gh, lists=False, **more):
        self.silent = Silent(gh, lists)
        found = homes.ByHome(self.silent, gh, registry(app=("forge", 70, "private"), control=("forge", 72, "private"), **{**self.AT_GITHUB, **more}), "acme")
        here = {r["name"]: r for r in gh.repos}
        gh._all_pulls = lambda _org, repo: []
        found._facts = lambda _org, repo: {key: value for key, value in {"name": repo, "private": True, "default_branch": "main", **here.get(repo, {}), "place": "forge"}.items() if key != "id"}
        return found

    def setUp(self):
        super().setUp()
        for patch in (mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}), redirect_stdout(io.StringIO())):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)


class Tickets(Round, plane.Base):
    def round(self, *items, **more):
        more = more or {"paused": ("github", 0, "private")}          # one business.yml leaves out: it is not among the unread
        real, self.gh = self.gh, self.away(self.gh, **more)
        try:
            return self.plan(*items)
        finally:
            self.gh = real

    def test_it_is_in_the_plan_with_its_number_and_never_asked_for(self):
        p = self.round()
        self.assertEqual([(r["repo"], r["id"]) for r in p["repos"]["included"]], [("app", 70), ("site", 71)])
        self.assertEqual([w for w in p["warnings"] if "GitHub" in w], ["GitHub gave no list of the repositories (no answer): 1 unread this round, everything about them stays as it was: site"])
        self.assertEqual([call for call in self.silent.heard if "site" in call], [])

    def test_silence_an_error_of_its_own_and_a_refusal_are_told_apart(self):
        real, said = self.gh, {}
        for error in ((0, "timed out"), (503, "Unicorn"), (401, "Bad credentials"), (403, "rate limit"), (404, "Not Found")):
            self.gh = self.away(real)
            self.silent.error = error
            try:
                said[error[0]] = self.plan()["warnings"][0].split(":")[0]
            except GitHubError as refused:
                said[error[0]] = refused.status
        self.gh = real
        self.assertEqual(said, {0: "GitHub gave no list of the repositories (no answer)", 503: "GitHub gave no list of the repositories (GitHub's own error 503)",
                                401: 401, 403: 403, 404: 404}, "a refusal ends the Plan, as ever")

    def test_it_stops_answering_after_the_list(self):
        """The list came, and then nothing: the round names what it did not read, in one line, first."""
        self.gh.add_repo("tool")
        client = self.away(self.gh, lists=True, tool=("github", 0, "private"))
        real = self.gh.open_items

        def items(owner, repo):
            if repo == "tool":
                self.silent.silent = "GET issues"
                raise GitHubError(0, "GET", "issues", "timed out")
            return real(owner, repo)
        self.silent.open_items, self.gh = items, client
        p = self.plan(plane.item(8, labels=["ghost-ready", "repo:tool"]))
        self.assertEqual([w for w in p["warnings"] if "tool" in w], [p["warnings"][0]])
        self.assertIn("GitHub is silent since GET issues, so this round asked it nothing more. unread: tool; read in part: ", p["warnings"][0])
        self.assertEqual((self.filed(p), p["plane_updates"]), ([], []))

    def test_its_items_wait_and_so_does_one_no_list_names(self):
        ask = lambda n, repo: plane.item(n, labels=["ghost-ready", f"repo:{repo}"])  # noqa: E731
        p = self.round(ask(7, "app"), ask(8, "site"), ask(9, "nowhere"))
        self.assertEqual(([a["item"]["ref"] for a in self.filed(p)], p["plane_updates"]), (["ACME-7"], []))
        self.assertEqual([(n["ref"], n["why"].split(":")[0]) for n in p["plane_notes"]], [("ACME-8", "waits"), ("ACME-9", "waits")])

    def test_a_private_one_s_name_stays_out_of_public_repositories(self):
        planner = plane.planner._Planner(self.cfg, self.away(self.gh), fx.NOW, 2, ())
        planner.load_repos()
        self.assertIn("site", planner.private_names())
        self.assertTrue(planner.unread("nowhere"))

    def test_with_github_there_a_round_is_what_it_was(self):
        """The list came: nothing is unread, and "no such repository" is said."""
        ask = plane.item(9, labels=["ghost-ready", "repo:nowhere"])
        before = self.plan(ask)
        client = self.away(self.gh, lists=True)
        client._gh = self.gh
        real, self.gh = self.gh, client
        p, self.gh = self.plan(ask), real
        self.assertEqual({k: v for k, v in p.items() if k != "repos"}, {k: v for k, v in before.items() if k != "repos"})
        self.assertIn("repo-unknown", str(before["plane_updates"]) + str(before))

    def test_a_business_with_none_on_the_forge_plans_nothing_without_the_list(self):
        self.gh.fail["org_repos"] = GitHubError(0, "GET", "repos", "timed out")
        for client in (self.gh, homes.ByHome(self.gh, None, registry(app=("github", 70, "private")), "acme")):
            real, self.gh = self.gh, client
            with self.assertRaises(GitHubError):
                self.plan()
            self.gh = real


class LeadRequests(Round, lead.Base):
    def test_a_request_for_it_waits(self):
        self.gh.add_repo("site")
        real, self.gh = self.gh, self.away(self.gh)
        for repo in ("site", "nowhere"):
            p = self.plan(lead.request(repo=repo))
            self.assertEqual((self.filed(p), p["lead_results"]), ([], []), "no answer: it stays pending at the broker")


class Events(Round, events.TheTick):
    def test_a_ticket_of_it_is_not_answered(self):
        """`noted` would end it at the broker."""
        self.gh = self.away(self.gh)
        closes = [{"key": "e" + n * 24, "made": None, "ref": ref, "outcome": "proposed"} for n, ref in (("a", "site#78"), ("b", "nowhere#5"), ("c", "app#6"))]
        self.assertEqual([(r["ref"], r["closed"]) for r in self.plan({"tickets": [], "closes": closes})["event_results"]], [("app#6", "closed")])


class Keeper(Round, keeper.Planned):
    def test_a_card_done_there_waits(self):
        self.card()
        self.gh = self.away(self.gh)
        p = self.plan([keeper.request(verdict="done", evidence="site#40", body="The error page wording shipped in site#40.")])
        self.assertEqual((self.kept(p), self.results(p)), ([], set()))
        self.assertIn("waits", " ".join(w for w in p["warnings"] if "site#40" in w))


class OneRound(unittest.TestCase):
    """github.GitHub, the real one, before a server that does what the test says."""

    def setUp(self):
        test = self
        self.asked, self.says = [], lambda _path: None

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append(self.path)
                status = test.says(self.path)
                if status is None:
                    return self.connection.close()           # no answer
                self.send_response(status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def handle(self):
                with contextlib.suppress(ConnectionError, ValueError, OSError):
                    super().handle()

            def log_message(self, *_args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.gh = github.GitHub("x", api=f"http://127.0.0.1:{server.server_port}")
        for patch in (mock.patch.object(github.time, "sleep"), redirect_stdout(io.StringIO())):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)

    def ask(self, path):
        before = len(self.asked)
        with contextlib.suppress(GitHubError):
            self.gh.get(path)
        return len(self.asked) - before

    def test_after_one_question_without_an_answer_and_the_short_one_nothing_is_asked(self):
        self.gh.one_round = True
        self.assertGreaterEqual(self.ask("repos/o/a/issues"), 5)
        self.assertEqual([path for path in self.asked if "rate_limit" in path], ["/rate_limit"], "asked once, with no second try")
        self.assertEqual((self.ask("repos/o/b/issues"), self.gh.silent.split(" (")[0]), (0, "GET issues"))
        with self.assertRaises(GitHubError) as refused:
            self.gh.get("repos/o/b")
        self.assertEqual(refused.exception.status, 0)

    def test_one_that_hangs_alone_is_the_only_one_lost(self):
        """GitHub answers the short question, with a refusal or an error too: the round goes on, and that one question isn't asked again."""
        for status in (200, 403, 503):
            self.setUp()
            self.gh.one_round, self.says = True, lambda path: None if "search" in path else status if "rate_limit" in path else 200  # noqa: B023
            self.assertGreaterEqual(self.ask("search/issues?q=one"), 5)
            self.assertEqual((self.ask("search/issues?q=two"), self.gh.silent), (0, ""))
            self.assertEqual((self.gh.get("repos/o/a/issues"), self.gh.get("repos/o/b/issues"), self.gh.silent), ({}, {}, ""))

    def test_of_questions_asked_at_once_one_asks_whether_github_is_there(self):
        """Plan asks some reads a few at a time (agentlib/readahead.py)."""
        for there, silent in ((None, True), (200, False)):
            self.setUp()
            self.gh.one_round, together, seen = True, threading.Barrier(4), set()

            def says(path):
                if "rate_limit" in path:
                    return there  # noqa: B023
                if path not in seen:  # noqa: B023
                    seen.add(path)  # noqa: B023
                    together.wait(60)  # noqa: B023    all four are asked before any is tried again
            self.says = says
            with redirect_stdout(io.StringIO()) as said:
                threads = [threading.Thread(target=self.ask, args=(f"repos/o/{name}/issues",)) for name in "abcd"]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            self.assertEqual((self.asked.count("/rate_limit"), said.getvalue().count("::warning::"), bool(self.gh.silent)), (1, int(silent), silent))
            self.assertEqual(self.gh.endpoint_calls["rate_limit"], 1)

    def test_one_under_way_when_github_is_given_up_on_is_not_tried_again(self):
        self.gh.one_round = True
        self.says = lambda _path: setattr(self.gh, "silent", "GET pulls")
        self.ask("repos/o/a/issues")
        self.assertEqual(self.gh.calls, 1)

    def test_past_the_deadline_the_short_question_is_not_asked(self):
        self.gh.one_round, self.gh.deadline = True, github.time.time() - 1
        self.assertIs(self.gh._there(), True)
        self.assertEqual(self.asked, [])

    def test_an_answer_of_any_kind_is_one(self):
        self.gh.one_round, tries = True, []
        for says in (lambda _p: 503, lambda _p: 403, lambda _p: 404, lambda _p: tries.append(1) or (None if len(tries) % 4 else 502)):
            self.says = says
            self.ask("repos/o/a/issues")
            self.assertEqual(self.gh.silent, "")

    def test_only_a_round_s_client_gives_up(self):
        """Every other one, and a round's while no repository has moved (`homes.by_home`), asks on as before."""
        self.assertGreaterEqual(self.ask("repos/o/a/issues"), 4)
        self.assertGreaterEqual(self.ask("repos/o/b/issues"), 4)
        cfg = plane.cfg()
        self.assertIs(homes.by_home(self.gh, cfg, registry=registry(app=("github", 70, "private")), one_round=True), self.gh)
        self.assertIs(self.gh.one_round, False)
        homes.by_home(self.gh, cfg, registry=registry(app=("forge", 70, "private")), lacking="a test")
        self.assertIs(self.gh.one_round, False)
        homes.by_home(self.gh, cfg, registry=registry(app=("forge", 70, "private")), lacking="a test", one_round=True)
        self.assertIs(self.gh.one_round, True)


class TheRows(unittest.TestCase):
    def client(self, rows, **homes_of):
        return homes.ByHome(mock.Mock(**{"org_repos.return_value": rows}), None, registry(**homes_of), "acme")

    def test_as_projects_yml_has_them(self):
        gh = self.client([], site=("github", 71, "private"), web=("github", 0, "public"))
        gh.unlisted = {"site": "away", "web": "away"}
        self.assertEqual([(r["name"], r.get("id"), r["private"], r["visibility"], r["archived"], r["unread"]) for r in homes.unread(readonce.Remembered(gh))],
                         [("site", 71, True, "private", False, "away"), ("web", None, False, "public", False, "away")])
        self.assertEqual(homes.unread(FakeGitHub()), [])

    def test_another_number_than_github_s_is_said_and_github_s_counts(self):
        gh = self.client([{"name": "site", "id": 9, "private": True}, {"name": "app", "id": 70}], site=("github", 71, "private"), app=("github", 70, "private"))
        with redirect_stdout(io.StringIO()) as said:
            self.assertEqual([r["id"] for r in homes.org_repos(gh, "acme")], [9, 70])
        self.assertEqual(said.getvalue().count("::warning::"), 1)
        self.assertIn("site is GitHub's repository 71, and GitHub says 9", said.getvalue())


class TheDoctor(unittest.TestCase):
    def ids(self, rows, **homes_of):
        with mock.patch.object(projects, "load", lambda: registry(**homes_of)):
            return doctor_steps.Collector(None, "acme", rows, fx.NOW, control_repo="control").project_ids()

    def test_a_wrong_number_is_a_ticket(self):
        rows = [{"name": "site", "id": 9}, {"name": "app", "id": 70}, {"name": "new", "id": 5}]
        found = self.ids(rows, site=("github", 71, "private"), app=("github", 70, "private"))
        self.assertEqual(found, [{"repo": "site", "said": 71, "is": 9}])
        (ticket,) = doctor.check_project_ids({"control_repo": "control", "project_ids": found})
        self.assertEqual((ticket.key, ticket.action, ticket.lane), ("project_ids", "ticket", "lead"))
        self.assertIn("`site`: GitHub says 9, projects.yml says 71.", ticket.ticket_body)

    def test_a_missing_one_only_once_some_repository_has_moved(self):
        rows = [{"name": "app", "id": 70}, {"name": "new", "id": 5}]
        self.assertEqual(self.ids(rows, app=("github", 0, "private")), [])
        self.assertEqual(self.ids(rows, app=("forge", 70, "private")), [{"repo": "new", "said": 0, "is": 5}])
        self.assertEqual(doctor.check_project_ids({"project_ids": []}), [])

    def test_a_file_that_can_t_be_read_is_no_right_number(self):
        for error in (OSError("gone"), projects.ProjectsError("line 3")):
            with mock.patch.object(projects, "load", side_effect=error):
                one = doctor_steps.Collector(None, "acme", [{"name": "site", "id": 9}], fx.NOW, control_repo="control")
                self.assertEqual(one.project_ids(), [])
            self.assertEqual(one.unread_checks, {"project_ids"})
            self.assertNotIn("project_ids", doctor.checks_that_ran({"unread_checks": sorted(one.unread_checks)}, None, []))
            self.assertIn("projects.yml", one.problems[0])


if __name__ == "__main__":
    unittest.main()
