"""A tick on GitHub after the control repository's code has moved to the lab
forge (agentlib/moved.py, agentlib/homes.py): Plan, Act and Status as tick.yml
runs them, with the real client and what it refuses, against GitHub's own
addresses on this machine (tests/github_server.py). The engine's records and
runs are asked there; its code, pull requests and tickets are not, though
their old copies still lie there."""

import contextlib
import copy
import io
import json
import os
import re
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, OWNER, FakeGitHub
from github_server import GitHubServer

import act
import plan as plan_step
import status
from agentlib import github, homes, moved, projects, runtime, schedules
from test_act_by_home import Pulls
from test_homes import as_forge, registry

TICKET, OLD, LABELLED, LANDS = 100001, 34, 35, 100012


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz else NOW.replace(tzinfo=None)


def world(moved_here: bool = False, copies: bool = False) -> FakeGitHub:
    """GitHub with the engine's records in the control repository and its tickets (`copies`: only their old copies, as after a
    move), or the forge (`moved_here`), which has no record."""
    gh = FakeGitHub()
    for name in ("app", "web", fx.CONTROL):
        gh.add_repo(name)
    if not moved_here:
        gh.state_issue("Reviews", 2, [fx.ledger("web", 11, fx.SHA, "approve", "low")])
        gh.state_issue("Runs", 3, [])
        gh.digest(5, "doctor", body="A digest.")
        for row in gh.control_issues:
            row.setdefault("body", "")
    gh.add_issue("web", 11)
    gh.add_pull("web", 12, 11)
    gh.checks[("web", fx.SHA)] = [fx.check()]
    gh.add_issue("web", 21)
    if copies:
        gh.add_issue(fx.CONTROL, OLD)
        gh.add_issue(fx.CONTROL, LABELLED, labels=("agent-ready", "agent-state"))       # somebody put a record's label on a ticket
        gh.comment_map[(fx.CONTROL, LABELLED)] = [fx.ledger("web", 11, fx.SHA, "approve", "low")]
    else:
        gh.add_issue(fx.CONTROL, TICKET)
    return gh


class SplitTick(unittest.TestCase):
    def tick(self, home: str, *steps, app: str = "github"):
        """One tick, and what GitHub was asked of the control repository. `steps`: which come after Plan."""
        on_github, on_forge = world(copies=home == "forge"), world(moved_here=True)
        if app == "forge":
            on_forge.add_issue("app", LANDS - 1)
            on_forge.add_pull("app", LANDS, LANDS - 1)
            on_forge.checks[("app", fx.SHA)] = [fx.check()]
            on_github.comment_map[(fx.CONTROL, 2)].append(fx.ledger("app", LANDS - 1, fx.SHA, "approve", "low"))
        server = GitHubServer(on_github, fx.ORG, fx.CONTROL)
        self.addCleanup(server.close)
        where = registry(app=app, web="github", **{fx.CONTROL: home})
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "business.yml"), "w", encoding="utf-8") as handle:
                handle.write(f"org: {fx.ORG}\ncontrol_repo: {fx.CONTROL}\nlabels:\n  state: agent-state\n  digest: digest\n")
            with open(os.path.join(folder, "projects.yml"), "w", encoding="utf-8") as handle:
                handle.write("projects:\n" + "".join(f"  {name}:\n    home: {place}\n" for name, place in (("app", app), ("web", "github"), (fx.CONTROL, home))))
            guard = moved.Moved(folder)
            made = []

            def by_home(gh, cfg, *_args, writer=None, pulls=None, **_more):
                made.append(homes_by_home(gh, cfg, registry=where))
                if isinstance(made[-1], homes.ByHome):
                    made[-1]._forge = as_forge(copy.deepcopy(on_forge))
                    if writer and pulls:            # Act: the only one of the three that writes there
                        self.wrote = made[-1]._forge
                        made[-1]._write, made[-1]._pulls = self.wrote, Pulls(self.wrote)
                return made[-1]
            homes_by_home, out, path = homes.by_home, io.StringIO(), os.path.join(folder, "plan.json")
            env = {"GH_TOKEN": "read", "CONTROL_TOKEN": "own", "WRITE_TOKEN": "write", "GITHUB_API_URL": server.url, "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "AGENTS_ENABLED": "true",
                   "GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_REF_NAME": "main", "GITHUB_ACTOR": ACTIONS_BOT, "AGENT_ACCOUNT_COUNT": "2", "AGENT_LANE": fx.gated_cfg().lane}
            with mock.patch.dict(os.environ, env), mock.patch.object(github.GitHub, "moved", guard), mock.patch.object(github, "_test_api", server.url), mock.patch.object(homes, "by_home", by_home), mock.patch.object(projects, "load_homes", lambda *_a: where), mock.patch.object(projects, "load", lambda *_a: where), \
                    mock.patch("agentlib.config.load", lambda *_a, **_k: fx.gated_cfg()), mock.patch.object(schedules, "load_all", lambda *_a: []), mock.patch.object(projects, "trial_refusals", lambda *_a: []), mock.patch.object(plan_step, "datetime", Clock), \
                    mock.patch.object(runtime, "now", lambda: NOW), contextlib.redirect_stdout(out):
                os.environ.pop("AGENT_RUN_PLACE", None)
                codes = [plan_step.main(["--out", path])]
                self.assertEqual(codes, [0], out.getvalue()[-3000:])
                self.assertTrue(os.path.exists(path), out.getvalue()[-3000:] + str(server.unknown))
                with open(path, encoding="utf-8") as handle:
                    plan = json.load(handle)
                for step in steps:
                    codes.append(step(path))
        self.out = out.getvalue()
        return plan, codes, server

    def engines(self, server):
        """Everything GitHub was asked of the control repository is about the engine's records and runs."""
        records = {row["number"] for row in server.world.control_issues}       # the ones this tick made too
        for method, rest, query, body in server.about(fx.CONTROL):
            if rest == "issues":
                labels = body.get("labels") if method == "POST" else query.get("labels", "").split(",")
                self.assertTrue(moved.is_record(labels), (method, query, body))
            elif rest == "graphql":
                self.assertRegex(json.dumps(body["variables"]), r'"label": "(agent-state|digest|desk-call)"')
            else:
                number = re.match(r"issues/([0-9]+)(?:/comments)?\Z", rest)
                self.assertTrue(int(number.group(1)) in records if number else rest.startswith("actions/"), (method, rest))
        self.assertEqual(server.unknown, [])

    def test_the_plan_is_the_same_and_no_old_copy_is_looked_at(self):
        plans = {home: self.tick(home) for home in ("github", "forge")}
        for home, (_plan, codes, _server) in plans.items():
            self.assertEqual(codes, [0], home)
        before, after = (plans[home][0] for home in ("github", "forge"))
        for key in ("actions", "waiting", "warnings"):
            self.assertEqual(before[key], after[key], key)
        self.assertEqual({(a["repo"], a.get("issue")) for a in after["actions"] if a["type"] == "work"}, {(fx.CONTROL, TICKET), ("web", 11)}, "its ticket on the forge, and none of the copies")
        self.engines(plans["forge"][2])
        self.assertTrue(any(rest == "issues/34/events" or "issues" == rest and "labels" not in query for _m, rest, query, _b in plans["github"][2].about(fx.CONTROL)), "asked there as long as it lives there")

    def test_act_and_status_keep_the_records_and_start_runs_there(self):
        plan, codes, server = self.tick("forge", lambda path: act.main([path]), lambda path: status.main(["--update", path]))
        self.assertEqual(codes, [0, 0, 0], self.out[-3000:])
        self.engines(server)
        made = [(rest, body) for method, repo, rest, body in server.made if repo == fx.CONTROL]
        self.assertEqual([rest for rest, _body in made if rest.startswith("actions/")], ["actions/workflows/work.yml/dispatches"] * 2 + ["actions/workflows/review.yml/dispatches"])
        self.assertEqual([body["body"].split(" repo=")[0] for rest, body in made if rest == "issues/3/comments"], ["<!-- agent-run kind=start"] * 2 + ["<!-- agent-review-start kind=start"], "a line in Runs before each")
        self.assertEqual({(body["inputs"]["repo"], body["inputs"].get("issue")) for rest, body in made if rest.startswith("actions/workflows/work")}, {(fx.CONTROL, str(TICKET)), ("web", "11")})
        # A Split line only where the business's policy has the size check.
        self.assertEqual([body["title"] for rest, body in made if rest == "issues" and body["title"] != "Split 2026-11"], ["Waits 2026-11", "Status"], "records that weren't there yet")

    def test_a_ticket_and_an_approved_change_that_live_there_are_acted_on_there(self):
        """Labels, comments and the landing, by the whole tick with the real client and its refusals in front of GitHub."""
        plan, codes, server = self.tick("forge", lambda path: act.main([path]), lambda path: status.main(["--update", path]), app="forge")
        self.assertEqual(codes, [0, 0, 0], self.out[-3000:])
        self.assertEqual([a["pr"] for a in plan["actions"] if a["type"] == "merge" and a["repo"] == "app"], [LANDS], plan["waiting"])
        self.assertEqual([(row[0], row[1]) for row in self.wrote.log if row[0] == "land"], [("land", "app")])
        self.assertEqual([row[:3] for row in self.wrote.log if row[0] == "comment"], [("comment", "app", LANDS)], "the approving run, written down for the ledgers")
        self.assertEqual(server.about("app"), [], "nothing about it was asked of GitHub")
        self.engines(server)


if __name__ == "__main__":
    unittest.main()
