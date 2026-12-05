"""What each project shipped, and the accounts' usage, for the session store
(agentlib/shipments.py, agentlib/storesources.py, docs/projects.md "How a
project ships"). Fixtures only: made-up organisation, projects and runs."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import markers, projects, sessionids, shipments, storesources  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
ORG = "example-org"


def iso(moment):
    return markers.iso(moment)


def registry(**entries) -> projects.Registry:
    lines = ["projects:"]
    for name, extra in entries.items():
        lines += [f"  {name}:", "    status: paused", '    about: "A made-up project for the tests."', "    visibility: private",
                  "    release_by: workflow", '    release_flow: "A tag on main runs release.yml."']
        lines += [f"    {line}" for line in extra]
    return projects.parse("\n".join(lines) + "\n")


class StubGitHub:
    """GET answers by path, and every path asked for."""

    def __init__(self, answers: dict, repos: dict):
        self.answers, self.repos, self.asked = answers, repos, []

    def repo(self, org, name):
        return self.repos.get(name)

    def get(self, path, **params):
        self.asked.append((path, params))
        found = self.answers.get(path)
        if isinstance(found, Exception):
            raise found
        if isinstance(found, dict) and "pages" in found:
            return found["pages"].get(params.get("page", 1), [])
        return found


def release(tag, at, draft=False, pre=False):
    return {"tag_name": tag, "name": f"Release {tag}", "published_at": iso(at), "draft": draft, "prerelease": pre,
            "html_url": f"https://github.com/{ORG}/app/releases/tag/{tag}"}


def pull(number, sha, at, merged=True):
    return {"number": number, "merge_commit_sha": sha, "merged_at": iso(at) if merged else None, "updated_at": iso(at)}


class RegistryTest(unittest.TestCase):
    def test_how_a_project_ships(self):
        reg = registry(app=["shipped_by: release", 'shipped_where: "the app stores"'], site=["shipped_by: deploy", "deploy_workflow: deploy.yml"])
        app, site = reg.get("app"), reg.get("site")
        self.assertEqual((app.shipped_by, app.shipped_where, site.shipped_by, site.deploy_workflow), ("release", "the app stores", "deploy", "deploy.yml"))

    def test_rules(self):
        for extra, words in ((["shipped_by: tag"], "shipped_by must be one of"), (["shipped_by: deploy"], "go together"),
                             (["deploy_workflow: deploy.yml"], "go together"), (["shipped_by: deploy", "deploy_workflow: ../x.yml"], "workflow file"),
                             (['shipped_where: "somewhere"'], "goes with")):
            with self.assertRaises(projects.ProjectsError) as caught:
                registry(app=extra)
            self.assertIn(words, str(caught.exception), extra)
        text = ("projects:\n  app:\n    status: paused\n    about: \"A made-up project for the tests.\"\n    visibility: private\n"
                "    shipped_by: release\n")
        with self.assertRaises(projects.ProjectsError) as caught:
            projects.parse(text)
        self.assertIn("ships by nothing", str(caught.exception))


class ReleasesTest(unittest.TestCase):
    def setUp(self):
        self.reg = registry(app=["shipped_by: release", 'shipped_where: "the app"'], quiet=[])
        self.repos = {"app": {"id": 4242, "default_branch": "main"}, "quiet": {"id": 77}}

    def gh(self, **more):
        answers = {
            f"repos/{ORG}/app/releases": [release("v1.2.0", NOW - timedelta(hours=5)), release("v1.2.0-rc1", NOW - timedelta(days=1), pre=True),
                                          release("v1.1.0", NOW - timedelta(days=20)), release("v1.3.0", NOW, draft=True)],
            f"repos/{ORG}/app/pulls": {"pages": {1: [pull(12, "c" * 40, NOW - timedelta(days=2)), pull(11, "b" * 40, NOW - timedelta(days=3)),
                                                     pull(10, "a" * 40, NOW - timedelta(days=4)), pull(9, "9" * 40, NOW - timedelta(days=4), merged=False)]}},
            f"repos/{ORG}/app/compare/v1.1.0...v1.2.0-rc1": {"total_commits": 3, "commits": [{"sha": "a" * 40}, {"sha": "b" * 40}, {"sha": "d" * 40}]},
            f"repos/{ORG}/app/compare/v1.2.0-rc1...v1.2.0": {"total_commits": 1, "commits": [{"sha": "c" * 40}]},
        }
        answers.update(more)
        return StubGitHub(answers, self.repos)

    def test_each_release_with_what_it_carried(self):
        warnings = []
        found = shipments.collect(self.gh(), ORG, self.reg, NOW, warnings, days=3)
        self.assertEqual(warnings, [])
        self.assertEqual([(f["id"], f["prs"], f["prerelease"], f["previous"], f["complete"], f["commits"]) for f in found], [
            ("v1.2.0-rc1", [10, 11], True, "v1.1.0", True, 3),    # a direct push (d…) is no pull request
            ("v1.2.0", [12], False, "v1.2.0-rc1", True, 1),
        ])
        first = found[0]
        self.assertEqual((first["repo"], first["repo_id"], first["kind"], first["where"], first["at"]), ("app", 4242, "release", "the app",
                                                                                                       iso(NOW - timedelta(days=1))))
        self.assertTrue(first["url"].startswith("https://github.com/"))

    def test_only_the_last_days_and_never_a_draft(self):
        found = shipments.collect(self.gh(), ORG, self.reg, NOW, [], days=0)
        self.assertEqual(found, [])
        everything = shipments.collect(self.gh(), ORG, self.reg, NOW, [], days=60)
        self.assertEqual([f["id"] for f in everything], ["v1.1.0", "v1.2.0-rc1", "v1.2.0"])
        oldest = everything[0]
        # The first release there is: nothing before it to compare with, so not complete.
        self.assertEqual((oldest["prs"], oldest["previous"], oldest["complete"], oldest["commits"]), ([], None, False, None))

    def test_a_cut_compare_is_not_complete(self):
        gh = self.gh(**{f"repos/{ORG}/app/compare/v1.2.0-rc1...v1.2.0": {"total_commits": 400, "commits": [{"sha": "c" * 40}]}})
        found = shipments.collect(gh, ORG, self.reg, NOW, [], days=3)
        self.assertFalse(found[1]["complete"])

    def test_an_unreadable_project_is_a_warning(self):
        warnings = []
        gh = self.gh(**{f"repos/{ORG}/app/releases": GitHubError(403, "GET", "releases", "forbidden")})
        self.assertEqual(shipments.collect(gh, ORG, self.reg, NOW, warnings), [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("app", warnings[0])
        self.assertEqual(shipments.collect(self.gh(), ORG, None, NOW, []), [])

    def test_a_tag_the_store_cannot_key_is_left_out(self):
        warnings = []
        gh = self.gh(**{f"repos/{ORG}/app/releases": [release("release/2026-11", NOW - timedelta(hours=1)), release("v1.1.0", NOW - timedelta(days=20))]})
        self.assertEqual(shipments.collect(gh, ORG, self.reg, NOW, warnings), [])
        self.assertIn("cannot key", warnings[0])


class DeploysTest(unittest.TestCase):
    def test_each_new_commit_deployed_once(self):
        reg = registry(site=["shipped_by: deploy", "deploy_workflow: deploy.yml", 'shipped_where: "the site"'])
        runs = [{"id": 1, "head_sha": "1" * 40, "head_branch": "main", "conclusion": "success", "updated_at": iso(NOW - timedelta(days=2)),
                 "html_url": "https://github.com/example-org/site/actions/runs/1"},
                {"id": 2, "head_sha": "2" * 40, "head_branch": "main", "conclusion": "success", "updated_at": iso(NOW - timedelta(hours=3))},
                {"id": 3, "head_sha": "2" * 40, "head_branch": "main", "conclusion": "success", "updated_at": iso(NOW - timedelta(hours=2))},
                {"id": 4, "head_sha": "3" * 40, "head_branch": "preview", "conclusion": "success", "updated_at": iso(NOW - timedelta(hours=1))}]
        gh = StubGitHub({f"repos/{ORG}/site/actions/workflows/deploy.yml/runs": {"workflow_runs": runs},
                         f"repos/{ORG}/site/pulls": {"pages": {1: [pull(5, "2" * 40, NOW - timedelta(hours=4))]}},
                         f"repos/{ORG}/site/compare/{'1' * 40}...{'2' * 40}": {"total_commits": 1, "commits": [{"sha": "2" * 40}]}},
                        {"site": {"id": 99, "default_branch": "main"}})
        found = shipments.collect(gh, ORG, reg, NOW, [], days=1)
        # The hourly redeploy of the same commit (run 3) and another branch's run (4) are no deploys.
        self.assertEqual([(f["id"], f["kind"], f["prs"], f["sha"], f["workflow"], f["where"]) for f in found],
                         [("2", "deploy", [5], "2" * 40, "deploy.yml", "the site")])
        self.assertIn(("repos/example-org/site/actions/workflows/deploy.yml/runs", {"branch": "main", "status": "success", "per_page": 50}), gh.asked)


class StoreEventsTest(unittest.TestCase):
    TENANT = "example-co"     # the slug, as session_tick.py passes it

    def test_account_readings(self):
        feed = {"generated_at": iso(NOW), "accounts": [
            {"number": 1, "state": "available", "until": None, "utilization": 0.184, "window": "seven_day", "resets_at": iso(NOW + timedelta(days=3)),
             "as_of": iso(NOW - timedelta(hours=2))},
            {"number": 2, "state": "resting", "until": iso(NOW + timedelta(hours=4)), "utilization": None, "window": None, "resets_at": None,
             "as_of": None}]}
        first, second = storesources.account_events(self.TENANT, feed)
        self.assertEqual(first["payload"], {"engine": "claude", "account": "1", "label": "account 1", "state": "available", "used_pct": 18,
                                            "window": "seven_day", "resets_at": iso(NOW + timedelta(days=3)), "as_of": iso(NOW - timedelta(hours=2))})
        self.assertEqual(second["payload"], {"engine": "claude", "account": "2", "label": "account 2", "state": "resting",
                                             "until": iso(NOW + timedelta(hours=4)), "as_of": iso(NOW)})
        for event in (first, second):
            self.assertTrue(sessionids.valid_anchor(event["session"]["anchor"]))
            self.assertEqual(event["session"]["id"], sessionids.session_id(sessionids.tenant_id(self.TENANT), "accounts:claude"))
            self.assertEqual((event["session"]["kind"], event["source"]["adapter"]), ("accounts", "accounts"))
            self.assertRegex(event["source"]["key"], r"^accounts/claude/[12]/[0-9a-f]{64}$")
        # The same reading, the same key; another reading, another key.
        self.assertEqual(storesources.account_events(self.TENANT, feed)[0]["source"]["key"], first["source"]["key"])
        # A later tick: the feed's own time moves, the readings do not; an
        # account with no usage line keeps its key (its as_of is the feed's).
        later = dict(feed, generated_at=iso(NOW + timedelta(minutes=5)))
        self.assertEqual([e["source"]["key"] for e in storesources.account_events(self.TENANT, later)], [first["source"]["key"], second["source"]["key"]])
        later["accounts"] = [dict(feed["accounts"][0]), dict(feed["accounts"][1], until=iso(NOW + timedelta(hours=6)))]
        self.assertNotEqual(storesources.account_events(self.TENANT, later)[1]["source"]["key"], second["source"]["key"])
        feed["accounts"][0]["utilization"] = 0.3
        self.assertNotEqual(storesources.account_events(self.TENANT, feed)[0]["source"]["key"], first["source"]["key"])
        self.assertEqual(storesources.account_events(self.TENANT, None), [])

    def test_release_events(self):
        shipped = [{"repo": "app", "repo_id": 4242, "kind": "release", "id": "v1.2.0", "name": "Release v1.2.0", "url": "https://github.com/x",
                    "at": iso(NOW), "sha": None, "previous": "v1.1.0", "prerelease": False, "where": "the app", "workflow": None, "complete": True,
                    "commits": 3, "prs": [10, 11]}, {"repo": "odd", "kind": "tag"}]
        (event,) = storesources.release_events(self.TENANT, shipped)
        self.assertEqual(event["session"]["anchor"], "release:4242")
        self.assertEqual(event["session"]["id"], sessionids.session_id(sessionids.tenant_id(self.TENANT), "release:4242"))
        self.assertTrue(sessionids.valid_anchor("release:4242"))
        self.assertEqual(event["source"], {"adapter": "release", "key": "release/4242/release/v1.2.0"})
        self.assertEqual(event["payload"]["prs"], [{"pr": 10}, {"pr": 11}])
        self.assertNotIn("sha", event["payload"])
        self.assertEqual(event["occurred_at"], iso(NOW))
        self.assertEqual(storesources.release_events(self.TENANT, None), [])


if __name__ == "__main__":
    unittest.main()
