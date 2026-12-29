"""A home step's second job asks for the lab's checks on its ticket's commit and for that ticket's pull request, by the
grant it took (docs/security.md, "What else the broker does with that account"): held to the files the code and the
configuration name, to the ticket its chain began with, and to its try. What the forge is then asked is test_forge_checks.py's
and test_forge_pull.py's, for a run of either place the same."""

import json
import os
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgeid  # noqa: E402
import forgetokens  # noqa: E402
from test_broker import sign  # noqa: E402
from test_cache import work_claims  # noqa: E402
from test_forge_identity import REPO, run, setUpModule  # noqa: E402,F401
from test_forge_pull import ONE, TWO, Forge  # noqa: E402
from test_forge_tokens import FORGE as FORGE_HOST, PASSWORD  # noqa: E402
from test_run_chain import GRANT, ChainCase  # noqa: E402

JUDGE, FINISH = ".forgejo/workflows/work-judge.yml", ".forgejo/workflows/work-finish.yml"
CHECKS, PULL = "/v1/forge/checks", "/v1/forge/pull"
LISTED = {"forge_checks": [JUDGE, FINISH], "forge_pull": [FINISH]}
OWNER = REPO.split("/", 1)[0]


class Lab(Forge):
    """The same, and how a commit's checks stand."""

    def __call__(self, method, url, headers, body, timeout):
        if "/actions/" in url:
            return 200, b'{"workflow_runs": [], "total_count": 0}'
        return super().__call__(method, url, headers, body, timeout)


class StepPull(ChainCase):
    def setUp(self):
        super().setUp()
        self.listed(LISTED)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        os.makedirs(os.path.join(folder.name, "example"))
        for name, value in (("username", "forge-engine"), ("password", PASSWORD)):
            with open(os.path.join(folder.name, "example", name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        self.forge = Lab()
        self.broker.egress = types.SimpleNamespace(forge=forgetokens.ForgeTokens({"example": FORGE_HOST}, folder.name, http=self.forge, clock=lambda: self.now))
        self.is_step("finish", "work-finish.yml")

    def listed(self, routes):
        home = next(r for r in self.settings.businesses[0].forge.repositories if r.repository == REPO)
        home.routes.update({name: tuple(files) for name, files in routes.items()})

    def ask(self, route=PULL, grant=GRANT, **more):
        body = {"repo": "app", "issue": 7, **({"head": ONE, "title": "A change", "text": "What it does", "review": "Looks right."} if route == PULL else {"sha": ONE, "again": False}), **more}
        before = len(self.lines)
        answer = self.broker.handle("POST", route, {"authorization": f"Bearer {grant}"}, "192.0.2.9", json.dumps(body).encode())[:2]
        said = [line for line in self.lines[before:] if str(line.get("event")).startswith("forge_")]
        return (*answer, said[-1].get("reason") if said else None)

    def wrote(self):
        return [(m, p, sudo) for m, p, sudo in self.forge.calls if m != "GET"]

    def test_finish_has_its_tickets_pull_request_opened_and_approved(self):
        self.assertEqual(self.ask()[:2], (200, {"number": 1, "state": "opened"}))
        self.assertEqual(self.wrote(), [("POST", f"{OWNER}-work/app/pulls", "ghost-builder"), ("POST", f"{OWNER}-work/app/pulls/1/reviews", "ghost-reviewer")])
        (pull,) = self.forge.pulls
        # The branch is the ticket's and the base the repository's own: neither is the step's to say.
        self.assertEqual((pull["said"]["head"], pull["said"]["base"]), ("agent/issue-7", "main"))
        self.assertEqual(self.ask()[:2], (200, {"number": 1, "state": "there"}), "asked again it writes nothing")

    def test_only_for_the_ticket_its_chain_began_with(self):
        for route in (PULL, CHECKS):
            for other in ({"issue": 8}, {"repo": "agents"}, {"repo": "App"}):
                with self.subTest(route=route, other=other):
                    self.assertEqual(self.ask(route, **other), (403, {"error": "forbidden"}, "another_ticket"))
        for about in ({"repo": "app", "issue": "0", "subject": "plane:APP-1"}, {}, {"repo": "app"}, None, [], "app#7", {"repo": "app", "issue": 7}, {"repo": "app", "issue": "07"},
                      {"repo": ["app"], "issue": "7"}):
            self.is_step("finish", "work-finish.yml", about=about)
            if about is None:
                rows = self.rows.says["runs"]
                self.rows.says["runs"] = lambda ask, rows=rows: {"runs": {n: tie and {**tie, "about": None} for n, tie in rows(ask)["runs"].items()}}
            for route in (PULL, CHECKS):
                self.assertEqual(self.ask(route)[::2], (403, "another_ticket"), about)
        self.assertEqual(self.forge.calls, [])

    def test_it_says_no_branch_base_or_account(self):
        for more in ({"base": "main"}, {"branch": "main"}, {"user": "ghost-builder"}, {"labels": ["agent-may-merge"]}):
            self.assertEqual(self.ask(**more)[0], 400, more)
        self.assertEqual(self.forge.calls, [])

    def test_each_file_asks_what_it_is_listed_for(self):
        may = {("judge", "work-judge.yml"): {CHECKS}, ("finish", "work-finish.yml"): {CHECKS, PULL}}
        for step, file in (("prepare", "work.yml"), ("verify", "work-verify.yml"), ("decide", "work-decide.yml"), *may):
            self.is_step(step, file)
            for route in (CHECKS, PULL):
                with self.subTest(file=file, route=route):
                    status, _said, why = self.ask(route)
                    self.assertEqual((status, why) if status != 200 else 200, 200 if route in may.get((step, file), ()) else (403, "wrong_workflow"))

    def test_the_configuration_opens_it_and_no_wider_than_the_code(self):
        self.listed({"forge_checks": [], "forge_pull": []})
        self.assertEqual([self.ask(route)[2] for route in (CHECKS, PULL)], ["wrong_workflow"] * 2)
        self.listed({"forge_pull": [JUDGE, FINISH], "forge_checks": [".forgejo/workflows/work.yml"]})
        self.is_step("judge", "work-judge.yml")
        self.assertEqual(self.ask(PULL)[2], "wrong_workflow")
        self.is_step("prepare", "work.yml")
        self.assertEqual(self.ask(CHECKS)[2], "wrong_workflow")
        self.assertEqual(self.forge.calls, [])

    def test_a_grant_ends_with_its_try_and_another_s_is_none(self):
        self.assertEqual(self.ask(grant="x" * 43)[2], "no_grant")
        self.is_step("finish", "work-finish.yml", on=False)
        self.assertEqual(self.ask()[2], "no_grant")
        self.rows.says["holder"] = lambda ask: None
        self.assertEqual(self.ask()[0], 503)
        self.assertEqual(self.forge.calls, [])

    def test_a_limited_control_repository_asks_within_its_limit(self):
        """One that serves a trial's repository alone (forgeid.py `may`)."""
        forge = self.settings.businesses[0].forge
        home = next(r for r in forge.repositories if r.repository == REPO)
        for only, status in ((forgeid.Only(("work",), ("app",)), 200), (forgeid.Only(("review",), ("app",)), 403), (forgeid.Only(("work",), ("other",)), 403)):
            object.__setattr__(home, "only", only)
            for route in (CHECKS, PULL):
                self.assertEqual((self.ask(route)[0], self.ask(route)[2] == "outside_its_limit"), (status, status == 403), (only, route))

    def test_the_checks_are_started_on_its_own_branch_alone(self):
        status, answer, _ = self.ask(CHECKS, sha=TWO)
        self.assertEqual((status, answer["candidate"]), (200, "started"))
        self.assertEqual((self.forge.branches["candidate/issue-7"], self.wrote()), (TWO, [("POST", f"{OWNER}-work/app/branches", "")]))
        self.assertEqual(self.ask(CHECKS, sha=TWO)[1]["candidate"], "there")

    def test_an_identity_token_of_the_forge_opens_neither(self):
        """The job that has one is `Open`, which has nothing to ask here."""
        for route in (CHECKS, PULL):
            self.assertEqual(self.ask(route, grant=sign(run(), key="forge", kid="forge-1"))[0], 403)
        self.assertEqual(self.forge.calls, [])

    def test_a_run_at_github_asks_as_before(self):
        self.assertEqual(self.ask(grant=sign(work_claims()), repo="agents")[:2], (200, {"number": 1, "state": "opened"}))


if __name__ == "__main__":
    unittest.main()
