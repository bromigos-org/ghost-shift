"""The tick's Plan on the lab forge once nothing worked on lives at GitHub: it has no token for GitHub and asks it nothing
(docs/how-it-works.md, "A repository on the lab forge").

Run: python3 -m unittest discover -s tests -p test_plan_alone.py -v
"""

import contextlib
import dataclasses
import io
import json
import os
import tempfile
import unittest
import urllib.parse
from datetime import datetime
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import plan as plan_script
import tick_github
from agentlib import brokerclient, config, forgestarts, github, homes, projects
from agentlib.forgeread import ForgeError
from test_homes import as_forge

ENTRY = "  {}:\n    status: {}\n    about: \"A repository for testing.\"\n    visibility: private\n    home: {}\n"
KEPT = "    healthy: [bugs-triaged]\n    release_by: none\n"
BOTH = {fx.CONTROL: ("active", "forge"), "sandbox-work": ("active", "forge")}
# business.yml says which runs start on the forge: a tick there starts none that it doesn't list (tests/test_forge_starts.py).
RUNS = {"sandbox-work": ("work",)}


def registry(where):
    return projects.parse("projects:\n" + "".join(ENTRY.format(name, status, home) + (KEPT if status in ("active", "maintained") else "") for name, (status, home) in where.items()))


def forge(**more):
    gh = FakeGitHub()
    gh.add_repo("sandbox-work")
    gh.add_issue("sandbox-work", 1)
    return as_forge(gh, **{"state_list": lambda self, owner, repo, label: self.issues(owner, repo, labels=label, state="all"), **more})


class Clock(datetime):
    """The tests' own time for Plan, which asks `datetime.now` itself."""

    @classmethod
    def now(cls, tz=None):
        return NOW


class WithoutAToken(unittest.TestCase):
    def tick(self, where, there=None, answer=(503, {"reason": "no_app"}), runs=RUNS, ledgers=None, sources=None):
        """scripts/plan.py as tick.yml runs it on the forge. A client with a token would fail the test; what the one
        without is asked, and refuses unsent, is in `self.refused`. `ledgers`: what the step before fetched from the
        session store; `sources`: business.yml's `ledger_sources`."""
        out, sent, listed = io.StringIO(), [], registry(where)
        there = there or forge()

        def opened(client, method, url, *_args, **_kwargs):
            sent.append(url)
            raise AssertionError(f"GitHub was asked {url}")

        self.refused, refuse = [], github.NoGitHub._open

        def refused(client, method, url, *args, **kwargs):
            self.refused.append(urllib.parse.urlsplit(url).path)
            return refuse(client, method, url, *args, **kwargs)

        with contextlib.ExitStack() as held, tempfile.TemporaryDirectory() as folder:
            for one in (contextlib.redirect_stdout(out),
                        mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.example:8080", "AGENT_RUN_PLACE": "forge", "GITHUB_RUN_ID": "77",
                                                     "GITHUB_API_URL": "http://forge.example/api/v1", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                                     "GITHUB_OUTPUT": os.path.join(folder, "output"), "TICK_BY": "", "GITHUB_EVENT_NAME": "schedule"}),
                        mock.patch.object(github.GitHub, "_open", opened), mock.patch.object(github.NoGitHub, "_open", refused),
                        mock.patch.object(brokerclient, "identity_token", return_value="x.y.z"), mock.patch.object(brokerclient, "answer", return_value=answer),
                        mock.patch.object(homes, "ForgeChecks", return_value=there), mock.patch.object(projects, "load", return_value=listed),
                        mock.patch.object(projects, "load_homes", return_value=listed), mock.patch.object(plan_script.config, "load", lambda path=None: dataclasses.replace(fx.cfg(), forge_runs=runs, **({"ledger_sources": sources} if sources else {}))),
                        mock.patch.object(plan_script.schedules, "load_all", lambda path: []), mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None),
                        mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), mock.patch.object(plan_script.runtime, "now", lambda: NOW)):
                held.enter_context(one)
            os.environ.pop("GH_TOKEN", None)
            path, lead = os.path.join(folder, "plan.json"), os.path.join(folder, "lead.json")
            with open(os.path.join(folder, forgestarts.FILE), "w", encoding="utf-8") as handle:
                json.dump({"chains": [], "files": {"work": True}}, handle)      # what scripts/lead_tick.py leaves beside the lead's file
            more = []
            if ledgers is not None:
                more = ["--ledgers", os.path.join(folder, "ledgers.json")]
                with open(more[1], "w", encoding="utf-8") as handle:
                    json.dump(ledgers, handle)
                held.enter_context(mock.patch.object(plan_script, "datetime", Clock))
            code = plan_script.main(["--accounts", "2", "--out", path, "--lead", lead, *more])
            plan = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    plan = json.load(handle)
        self.assertEqual(sent, [], "GitHub was asked")
        return code, plan, out.getvalue()

    def test_both_sandbox_repositories_on_the_forge_and_no_token_make_a_plan(self):
        code, plan, said = self.tick(BOTH)
        self.assertEqual(code, 0, said)
        self.assertIn(("work", "sandbox-work", 1), {(a["type"], a.get("repo"), a.get("issue")) for a in plan["actions"]}, plan["waiting"])
        self.assertIn("this Plan has no token for GitHub", said)
        self.assertEqual(plan["settings"], config.settings_digest(), "what scripts/next_starts.py compares")
        # The search over GitHub's merged pull requests is the one read the forge can't stand in for: the round says so and goes on.
        self.assertLessEqual(set(self.refused), {"/search/issues", "/rate_limit"})

    def test_the_histories_the_list_read_are_not_asked_for_one_by_one(self):
        """On 2026-12-28 the first Plan with agents' 308 tickets on the forge took 882 of its 900 seconds: only GitHub's client had the
        batch in front of it, so each start's label events were asked of the forge alone, one after the other."""
        batches, alone = [], []

        def many(_self, _owner, repo, numbers, _branches):
            batches.append((repo, numbers))
            return FakeGitHub.issue_reads(_self, _owner, repo, numbers, _branches)

        def one(_self, _owner, repo, number):
            alone.append((repo, number))
            return FakeGitHub.issue_events(_self, _owner, repo, number)
        code, plan, said = self.tick(BOTH, forge(issue_reads=many, issue_events=one))
        self.assertEqual(code, 0, said)
        self.assertIn(("work", "sandbox-work", 1), {(a["type"], a.get("repo"), a.get("issue")) for a in plan["actions"]}, plan["waiting"])
        self.assertEqual((batches, alone), ([("sandbox-work", [1])], []))

    def test_a_kind_business_yml_does_not_list_waits_there(self):
        code, plan, said = self.tick(BOTH, runs={})
        self.assertEqual(code, 0, said)
        self.assertNotIn("work", {a["type"] for a in plan["actions"]})
        self.assertIn("not on the forge yet", str(plan["waiting"]))

    def test_one_that_lives_at_github_and_no_token_stops_loudly(self):
        for status in ("active", "maintained", "paused", "trial"):
            with self.subTest(status=status):
                code, plan, said = self.tick({**BOTH, "site": (status, "github")})
                self.assertEqual((code, plan), (1, None))
                self.assertRegex(said, "::error::no plan: .*no_app")

    def test_one_the_forge_does_not_describe_stops_it_and_is_never_left_out(self):
        def away(_self, owner, repo):
            raise ForgeError(0, repo, "no answer")
        code, plan, said = self.tick(BOTH, forge(repo=away))
        self.assertEqual((code, plan), (1, None))
        self.assertIn("::error::planning failed", said)

    def test_no_repository_at_all_stops_loudly(self):
        self.assertEqual(self.tick({"old": ("retired", "github")})[:2], (1, None))


class TheList(unittest.TestCase):
    def client(self, where, alone=True):
        gh = github.NoGitHub("no token")
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            return homes.by_home(gh, fx.cfg(), registry=registry(where), alone=alone)

    def test_every_project_is_in_it(self):
        gh = self.client({**BOTH, "old": ("retired", "github"), "copy": ("fork", "github")})
        gh._forge = forge()
        rows = {row["name"]: row for row in gh.over(gh._gh).org_repos(fx.ORG)}
        self.assertEqual(sorted(rows), sorted([*BOTH, "old", "copy"]))
        self.assertEqual({name: row["archived"] for name, row in rows.items()}, {**dict.fromkeys(BOTH, False), "old": True, "copy": True})
        self.assertFalse([name for name, row in rows.items() if "id" in row], "the forge's number is another repository's at GitHub")

    def test_one_at_github_is_an_error_here_too(self):
        gh = self.client({**BOTH, "site": ("active", "github")})
        gh._forge = forge()
        with self.assertRaisesRegex(ForgeError, "no token for GitHub"):
            gh.org_repos(fx.ORG)

    def test_only_the_run_that_says_so_goes_without_github(self):
        gh = self.client(BOTH, alone=False)
        gh._forge = forge()
        self.assertRaises(github.GitHubError, gh.org_repos, fx.ORG)

    def test_what_nobody_works_on_is_asked_of_nobody(self):
        with mock.patch.object(projects, "load", return_value=registry({**BOTH, "old": ("retired", "github"), "copy": ("fork", "github")})):
            self.assertEqual(tick_github.at_github(), [])


if __name__ == "__main__":
    unittest.main()
