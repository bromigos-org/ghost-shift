"""The project keeper (docs/schedules.md, "The project keeper"): the `rota`
key, the health code computes (agentlib/projecthealth.py), today's slot of
the rota in the prepare job, and the file job's items and health block."""

import json
import os
import shutil
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import fake_github as fx  # noqa: E402
import schedule as sched  # noqa: E402
from agentlib import projecthealth, projects, schedules  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

NOW = datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)
KEEPER = """---
name: Project keeper
when: daily 05:40
tools: [github-read]
may_file: 9
file_to: tracker
shape: ticket
citations: true
rota: projects
---
Say how each of today's projects is doing, and what to do next.
"""
REGISTRY = projects.parse("""\
projects:
  tool:
    status: active
    about: "A command-line tool written in Go."
    visibility: public
    healthy: [ci-green, bugs-triaged, deps-current, docs-match, release-cadence]
    release_by: coordinator
    release_flow: "A v* tag runs release.yml."
    release_every_days: 30
  site:
    status: active
    about: "The company's website."
    visibility: private
    healthy: [ci-green, docs-match]
  old:
    status: retired
    about: "Kept for its history only."
    visibility: private
""")
WORKFLOW = """name: CI
on: [push]
jobs:
  test:
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-go@v5
      - uses: ./local-action
      - uses: docker://alpine:3
      - uses: goreleaser/goreleaser-action@e435ccd777264be153ace6237001ef4d979d3a7a # v6.4.0
"""


def run(workflow, conclusion, sha, created, attempt=1, status="completed"):
    return {"workflow": workflow, "status": status, "conclusion": conclusion, "head_sha": sha, "created_at": created, "attempt": attempt,
            "url": f"https://github.com/o/tool/actions/runs/{abs(hash((workflow, sha, created))) % 10000}"}


SNAPSHOT = {
    "repository": "tool", "visibility": "public", "default_branch": "master", "could_not_fetch": [],
    "open_issues": [
        {"number": 5, "labels": ["bug"], "created_at": "2026-11-01T00:00:00Z", "assignees": []},
        {"number": 6, "labels": ["bug"], "created_at": "2026-11-28T00:00:00Z", "assignees": []},
        {"number": 7, "labels": ["documentation"], "created_at": "2026-10-01T00:00:00Z", "assignees": ["someone"]},
    ],
    "open_pull_requests": [], "open_counts": {"issues": 3, "pull_requests": 0},
    "closed_in_last_14_days": [{"number": 3, "merged_at": "2026-11-20T00:00:00Z"}],
    "default_branch_runs": [run("Go checks", "success", "b", "2026-11-20T00:00:00Z"), run("Go checks", "success", "a", "2026-11-10T00:00:00Z")],
    "releases": [{"tag": "v0.2.6", "published_at": "2026-10-19T04:39:00Z", "url": "https://github.com/o/tool/releases/tag/v0.2.6"}],
}
FACTS = {
    "could_not_fetch": [], "head_at": "2026-11-20T00:00:00Z",
    "manifests": [{"path": "go.mod", "changed_at": "2026-03-01T00:00:00Z", "go": "1.22", "url": "https://github.com/o/tool/blob/master/go.mod"}],
    "actions": [{"action": "actions/checkout", "ref": "v4", "pinned": False, "major": 4, "latest": "v7.0.1", "latest_major": 7},
                {"action": "goreleaser/goreleaser-action", "ref": "e435", "pinned": True, "major": 6, "latest": "v6.4.0", "latest_major": 6}],
    "debt": {"todo": 0, "fixme": 2},
    "docs": {"paths": ["README.md", "docs"], "changed_at": "2026-11-15T00:00:00Z"},
    "unreleased": {"ahead_by": 3, "url": "https://github.com/o/tool/compare/v0.2.6...master", "commits": [{"sha": "abc", "title": "fix: a thing"}]},
}


class Loader(unittest.TestCase):
    def test_rota_rules(self):
        held = schedules.parse("project-keeper", KEEPER)
        self.assertEqual(held.rota, "projects")
        refused = {
            "without citations": KEEPER.replace("citations: true\n", ""),
            "with a repos list": KEEPER.replace("rota: projects\n", "rota: projects\nrepos: [tool]\n"),
            "with the web": KEEPER.replace("tools: [github-read]", "tools: [github-read, web]").replace("file_to: tracker\nshape: ticket\n", ""),
            "unknown rota": KEEPER.replace("rota: projects", "rota: weekly"),
            "a doctor": KEEPER.replace("rota: projects", "rota: projects\nkind: doctor").replace("file_to: tracker\nshape: ticket\n", ""),
        }
        for why, text in refused.items():
            with self.subTest(why), self.assertRaises(schedules.ScheduleError):
                schedules.parse("project-keeper", text)
        self.assertEqual(schedules.parse("x", KEEPER.replace("rota: projects\n", "")).rota, "")

    def test_this_businesss_keeper_loads_when_it_has_one(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules", "project-keeper.md")
        if not os.path.exists(path):
            self.skipTest("this copy has no project keeper")
        held = schedules.load_one(os.path.dirname(path), "project-keeper")
        self.assertEqual((held.rota, held.file_to, held.citations), ("projects", "tracker", True))
        self.assertIsNotNone(projects.load(), "a project keeper needs projects.yml")


class Health(unittest.TestCase):
    def test_actions_in_a_workflow(self):
        found = projecthealth.actions_in(WORKFLOW)
        self.assertEqual([(a["action"], a["pinned"], a["major"]) for a in found],
                         [("actions/checkout", False, 4), ("actions/setup-go", False, 5), ("goreleaser/goreleaser-action", True, 6)])

    def test_assess_decides_each_check(self):
        record = projecthealth.assess(REGISTRY.get("tool"), SNAPSHOT, FACTS, NOW)
        self.assertEqual(record["ci"]["state"], "green")
        self.assertEqual((record["bugs"]["open"], record["bugs"]["untriaged"], record["bugs"]["untriaged_refs"]), (2, 1, ["tool#5"]))
        self.assertEqual((record["release"]["days_since"], record["release"]["unreleased_commits"]), (42, 3))
        self.assertEqual([a["action"] for a in record["deps"]["actions_behind"]], ["actions/checkout"])
        self.assertEqual((record["docs"]["days_behind_code"], record["docs"]["merged_since_docs"]), (5, 1))
        self.assertEqual(record["checks"], {"ci-green": "ok", "bugs-triaged": "attention", "deps-current": "attention", "docs-match": "ok",
                                            "release-cadence": "attention"})
        self.assertEqual(record["overall"], "attention")
        self.assertEqual(projecthealth.line(record),
                         "tool: needs attention · CI green · bugs 2 open, 1 untriaged · release v0.2.6 42 days ago, 3 unreleased commits · "
                         "1 action(s) a major behind · stale: go.mod · go 1.22 · docs 5 days behind code · TODO/FIXME 0/2")

    def test_red_flaky_and_none(self):
        runs = [run("CI", "failure", "c", "2026-11-29T00:00:00Z"), run("CI", "success", "b", "2026-11-28T00:00:00Z", attempt=2),
                run("CI", "failure", "b", "2026-11-27T00:00:00Z")]
        record = projecthealth.assess(REGISTRY.get("site"), {**SNAPSHOT, "repository": "site", "default_branch_runs": runs, "releases": []}, {}, NOW)
        self.assertEqual((record["ci"]["state"], record["ci"]["failing"], record["ci"]["flaky"]), ("red", ["CI"], ["CI"]))
        self.assertEqual(record["checks"]["ci-green"], "attention")
        none = projecthealth.assess(REGISTRY.get("site"), {**SNAPSHOT, "default_branch_runs": []}, {}, NOW)
        self.assertEqual((none["ci"]["state"], none["checks"]["ci-green"], none["checks"]["docs-match"]), ("none", "attention", "attention"))

    def test_summary_is_metadata_and_the_block_round_trips(self):
        record = projecthealth.assess(REGISTRY.get("tool"), SNAPSHOT, FACTS, NOW)
        summary = projecthealth.summary(record, docs_gaps=2)
        self.assertEqual(set(summary), {"project", "status", "overall", "ci", "open_bugs", "untriaged_bugs", "days_since_release",
                                        "unreleased_commits", "docs_gaps", "checked_at", "checks"})
        self.assertNotIn("fix: a thing", json.dumps(summary))
        text = "digest\n" + projecthealth.block("project-keeper", 42, [summary])
        self.assertNotIn("--", text.split("<!--", 1)[1].rsplit("-->", 1)[0])
        back = projecthealth.blocks(text)
        self.assertEqual(len(back), 1)
        self.assertEqual((back[0]["project"], back[0]["docs_gaps"], back[0]["run"], back[0]["checks"]["ci-green"]), ("tool", 2, 42, "ok"))
        junk = '<!-- agent-project-health {"projects":[{"project":"a b","overall":"healthy","ci":"green","checked_at":"2026-11-30T00:00:00Z"},' \
               '{"project":"ok","overall":"fine","ci":"green","checked_at":"2026-11-30T00:00:00Z"}]} -->'
        self.assertEqual(projecthealth.blocks(junk), [])
        older = {**summary, "checked_at": "2026-11-23T14:00:00Z", "overall": "healthy"}
        newest = projecthealth.newest([{"body": projecthealth.block("k", 1, [older])}, {"body": text}])
        self.assertEqual([(n["project"], n["overall"]) for n in newest], [("tool", "attention")])


class FakeGitHub:
    """Answers the handful of reads `fetch` makes."""

    def __init__(self):
        self.calls = []

    def request(self, method, path, params=None, body=None):
        return self.get(path, params or {})

    def get(self, path, params=None, **more):
        params = {**(params or {}), **more}
        self.calls.append(path)
        if path == "repos/o/tool/commits":
            return [{"commit": {"committer": {"date": {"go.mod": "2026-03-01T00:00:00Z", "README.md": "2026-11-15T00:00:00Z"}.get(params.get("path"), "2026-11-20T00:00:00Z")}}}]
        if path == "repos/o/tool/contents":
            return [{"name": n} for n in ("go.mod", "README.md", "main.go", ".github")]
        if path == "repos/o/tool/contents/.github/workflows":
            return [{"name": "ci.yml"}, {"name": "notes.txt"}]
        if path.endswith("/releases/latest"):
            if "setup-go" in path:
                raise GitHubError(404, "GET", path, "Not Found")
            return {"tag_name": {"repos/actions/checkout/releases/latest": "v7.0.1"}.get(path, "v6.4.0")}
        if path == "search/code":
            if params["q"].startswith("FIXME"):
                raise GitHubError(403, "GET", path, "rate limited")
            return {"total_count": 4}
        raise AssertionError(path)

    def open_items(self, owner, repo):
        return [{"number": 5, "author_association": "MEMBER", "user": {"login": "a"}},
                {"number": 9, "author_association": "NONE", "user": {"login": "stranger"}}]

    def closed_items(self, owner, repo, since, pulls=True, issue_bodies=0):
        return [{"number": 3, "author_association": "NONE", "user": {"login": "bromigos-agent[bot]"}}]

    def file_text(self, owner, repo, path, ref):
        return {"go.mod": "module x\n\ngo 1.22\n", ".github/workflows/ci.yml": WORKFLOW}[path], "sha"


class Fetch(unittest.TestCase):
    def test_fetch_reads_what_the_snapshot_lacks(self):
        gh, cache = FakeGitHub(), {}
        facts = projecthealth.fetch(gh, "o", "tool", "master", NOW, cache)
        self.assertEqual([(m["path"], m["go"]) for m in facts["manifests"]], [("go.mod", "1.22")])
        self.assertEqual({a["action"]: a["latest_major"] for a in facts["actions"]}, {"actions/checkout": 7, "actions/setup-go": None, "goreleaser/goreleaser-action": 6})
        self.assertEqual(facts["debt"], {"todo": 4, "fixme": None})
        self.assertEqual(facts["docs"], {"paths": ["README.md"], "changed_at": "2026-11-15T00:00:00Z"})
        self.assertEqual(facts["could_not_fetch"], [])
        before = len(gh.calls)
        projecthealth.fetch(gh, "o", "tool", "master", NOW, cache)
        self.assertEqual(len([c for c in gh.calls[before:] if c.endswith("/releases/latest")]), 0, "each action's release is asked once a run")


class Prepare(unittest.TestCase):
    def setUp(self):
        self.dir = mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def test_todays_slot_and_the_health_file(self):
        covered = [{"name": "tool", "default_branch": "master"}, {"name": "site", "default_branch": "main"}, {"name": "other"}]
        days = projects.rota(REGISTRY)
        day = next(d for d, names in days.items() if "tool" in names)
        monday = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)  # a Monday
        local = monday + timedelta(days=projects.DAYS.index(day))
        mine, todays = sched.rota_today(REGISTRY, covered, local)
        self.assertEqual([r["name"] for r in mine], ["tool"])
        self.assertIn("tool", todays)
        note = sched.rota_note(todays + ["agents"], mine)
        self.assertIn("`tool`", note)
        self.assertIn("Not covered (not in scope for the engine): `agents`", note)
        with open(os.path.join(self.dir, "tool.json"), "w") as handle:
            json.dump(SNAPSHOT, handle)
        with open(os.path.join(self.dir, "index.md"), "w") as handle:
            handle.write("# Snapshot\n")
        cfg = mock.Mock(org="o", tz=timezone.utc, bot_login="bromigos-agent[bot]", opened_by_ours=fx.cfg().opened_by_ours)
        gh = FakeGitHub()
        gh_get = gh.get

        def get(path, params=None, **more):
            if "/compare/" in path:
                return {"ahead_by": 3, "html_url": "https://github.com/o/tool/compare/v0.2.6...master",
                        "commits": [{"sha": "abc", "commit": {"message": "fix: a thing\n\nbody"}}]}
            return gh_get(path, params)
        gh.get = get
        records = sched.write_health(cfg, gh, REGISTRY, mine, todays, NOW, self.dir)
        self.assertEqual(records[0]["release"]["unreleased_commits"], 3)
        with open(os.path.join(self.dir, projecthealth.FILE)) as handle:
            data = json.load(handle)
        self.assertEqual(data["projects"][0]["registry"]["release_by"], "coordinator")
        self.assertEqual(data["projects"][0]["authors"], {"own": [3, 5], "outsider": [9]})
        self.assertEqual(data["projects"][0]["line"], projecthealth.line(records[0]))
        with open(os.path.join(self.dir, "index.md")) as handle:
            self.assertIn(projecthealth.FILE, handle.read())


# A made-up policy.yml with triage (business-neutral: never this business's own file).
TRIAGE_POLICY = """
lead:
  owner: alice
  review_by: "2099-01-01"
start_alone:
  kinds: [fix, test, docs, chore, ci-fix, research]
  provenance: [owner_verified, ghost_filed, schedule_filed]
  exclude_repos: [infra]
always_ask:
  kinds: [feature-large, release, ops]
never:
  kinds: [money]
triage:
  roles:
    coordinator:
      kinds: [release, ops]
      repos: [infra]
  lead:
    enabled: true
"""


def triage_policy():
    from agentlib import policy as policies
    return policies.parse(TRIAGE_POLICY)


class FileJob(unittest.TestCase):
    RAW = [
        {"title": "Unknown subcommands exit 0 with shell code", "why": "A typo prints prompt code.", "acceptance": "Done when a test shows exit 2.",
         "kind": "fix", "repo": "tool", "size": 60, "evidence": ["main.go:72", "https://github.com/o/tool/actions/runs/9"], "module": "CLI"},
        {"title": "Crash reported by a user on startup", "why": "A user says it crashes.", "acceptance": "Done when a test covers it.",
         "kind": "fix", "repo": "tool", "size": 40, "evidence": ["tool#9"]},
        {"title": "Release v0.2.7 with the waiting fixes", "why": "Three fixes wait.", "acceptance": "Done when v0.2.7 is published.",
         "kind": "release", "repo": "tool", "size": 1, "evidence": ["https://github.com/o/tool/compare/v0.2.6...master"]},
        {"title": "Document the preview command's flags", "why": "Flags are undocumented.", "acceptance": "Done when the README names them.",
         "kind": "docs", "repo": "tool", "size": 30, "evidence": ["tool#3"]},
    ]
    AUTHORS = {"own": [3, 5], "outsider": [9]}

    def entries(self):
        record = projecthealth.assess(REGISTRY.get("tool"), SNAPSHOT, FACTS, NOW)
        return [{"health": record, "authors": self.AUTHORS}]

    def test_evidence_source(self):
        known = {"tool": self.AUTHORS}
        cases = {
            ("main.go:72",): "own", ("https://github.com/o/tool/blob/master/go.mod",): "own",
            ("https://github.com/o/tool/actions/runs/123",): "own", ("tool#5", "o/tool#3"): "own",
            ("https://github.com/o/tool/issues/5",): "own",
            ("tool#9",): "outsider", ("main.go:1", "https://github.com/o/tool/pull/9"): "outsider",
            ("tool#77",): "unknown", ("https://example.com/post",): "unknown", ("other#1",): "unknown",
            ("https://github.com/o/other/blob/main/x",): "unknown", ("https://github.com/o/tool/wiki/Page",): "unknown", (): "unknown",
            ("tool#9", "https://example.com/x"): "outsider",
        }
        for evidence, expected in cases.items():
            with self.subTest(evidence):
                self.assertEqual(projecthealth.evidence_source(list(evidence), "o", known)[0], expected)
        self.assertEqual(projecthealth.authors([
            {"number": 1, "author_association": "MEMBER", "user": {"login": "a"}},
            {"number": 2, "author_association": "NONE", "user": {"login": "stranger"}},
            {"number": 3, "author_association": "NONE", "user": {"login": "bromigos-agent[bot]"}},
        ], ("bromigos-agent[bot]",), fx.cfg()), {"own": [1, 3], "outsider": [2]})

    def test_only_a_proposal_resting_on_our_own_evidence_may_start(self):
        keeper = schedules.parse("project-keeper", KEEPER)
        sources = sched.keeper_sources(self.entries(), mock.Mock(org="o"))
        with mock.patch.object(sched.ticketshape, "goal_ids", return_value=None):
            items, notes, started = sched.shaped_tracker_items(self.RAW, keeper, mock.Mock(), ("fix", "docs", "test"),
                                                               lambda made: sources(made)[0] == projecthealth.OWN)
        self.assertEqual([m["title"] for m in started], ["Unknown subcommands exit 0 with shell code", "Document the preview command's flags"])
        self.assertEqual([i["title"] for i in items], ["Crash reported by a user on startup", "Release v0.2.7 with the waiting fixes"])
        with mock.patch.object(sched.ticketshape, "goal_ids", return_value=None), mock.patch.object(sched.policies, "load", triage_policy):
            out, health = sched.keeper_items(self.RAW, items, mock.Mock(org="o"), self.entries(), started)
        outsider, release = out
        self.assertIn("Evidence source: outsider (tool#9: opened by someone outside the organisation)", outsider["text"])
        self.assertIn("a person reads it and hands it over", outsider["text"])
        self.assertEqual(outsider["labels"], ["repo:tool"])
        # A release is the coordinator's (policy.yml triage.roles.coordinator), never the owner's Needs you.
        self.assertIn("For the lead", release["text"])
        self.assertNotIn("Needs you", release["text"])
        self.assertEqual(release["labels"], ["repo:tool", "for:coordinator"])
        self.assertTrue(health["table"].startswith("## Health (computed by code)"))
        self.assertEqual((health["summaries"][0]["project"], health["summaries"][0]["docs_gaps"]), ("tool", 1))

    def test_an_item_that_waits_for_a_person_gets_triages_lane_not_the_owners(self):
        """2026-12-14: "Verify world keeper can file after the rate limit
        resets" (an ops item) and "Verify the heartbeat and sign-up docs match
        what shipped" (research in a repository ghosts don't start in alone)
        sat in the owner's Needs you as `needs-owner`; policy.yml made both
        the coordinator's."""
        raw = [
            {"title": "Verify world keeper can file after the rate limit resets", "why": "Its digest did not file.",
             "acceptance": "Done when the next run's filing step is linked.", "kind": "ops", "repo": "tool", "size": 1,
             "evidence": ["https://github.com/o/tool/actions/runs/9"]},
            {"title": "Verify the heartbeat and sign-up docs match what shipped", "why": "The docs were edited with the change.",
             "acceptance": "Done when each passage is compared.", "kind": "research", "repo": "infra", "size": 1,
             "evidence": ["https://github.com/o/infra/pull/91"]},
        ]
        keeper = schedules.parse("project-keeper", KEEPER)
        with mock.patch.object(sched.ticketshape, "goal_ids", return_value=None):
            # Both are looks to take once, which are not filed now (tests/test_not_tickets.py): `filing.notes: file` here, for the lane.
            items, _notes, started = sched.shaped_tracker_items(raw, keeper, mock.Mock(filing=mock.Mock(keeps_notes=False)), ())
            with mock.patch.object(sched.policies, "load", triage_policy):
                out, _health = sched.keeper_items(raw, items, mock.Mock(org="o"), self.entries(), started)
        self.assertEqual(len(out), 2)
        for item in out:
            with self.subTest(item["title"]):
                self.assertNotIn("needs-owner", item["labels"])
                self.assertIn("for:coordinator", item["labels"])
                self.assertIn("For the lead", item["text"])
                self.assertNotIn("Needs you", item["text"])

    def test_keeper_lane_follows_triage_and_stays_the_owners_without_it(self):
        made = {"title": "Release v0.2.7", "kind": "release", "repo": "tool"}
        self.assertEqual(sched.keeper_lane(None, made), "owner")
        self.assertEqual(sched.keeper_lane(mock.Mock(triage=None), made), "owner")
        policy = triage_policy()
        self.assertEqual(sched.keeper_lane(policy, made), "coordinator")
        self.assertEqual(sched.keeper_lane(policy, {"title": "Check the guide", "kind": "research", "repo": "infra"}), "coordinator")
        self.assertEqual(sched.keeper_lane(policy, {"title": "A big new screen", "kind": "feature-large", "repo": "tool"}), "owner",
                         "an always_ask kind the coordinator's list does not name stays the owner's")
        # A kind only the owner ever decides stays his.
        self.assertEqual(sched.keeper_lane(policy, {"title": "Pay for a bigger plan", "kind": "money", "repo": "tool"}), "owner")

    def test_without_schedule_filed_everything_goes_to_the_tracker_with_its_source(self):
        keeper = schedules.parse("project-keeper", KEEPER)
        with mock.patch.object(sched.ticketshape, "goal_ids", return_value=None):
            items, _notes, started = sched.shaped_tracker_items(self.RAW, keeper, mock.Mock(), ())
            out, _health = sched.keeper_items(self.RAW, items, mock.Mock(org="o"), self.entries(), started)
        self.assertEqual(started, [])
        self.assertIn("Evidence source: own. A kind a ghost may do alone", out[0]["text"])
        self.assertIn("Module: CLI", out[0]["text"])


if __name__ == "__main__":
    unittest.main()


class PlanningPaths(unittest.TestCase):
    """The other company's project keeper, 2026-12-01 13:45 and 13:56 UTC: `plan_tickets`
    crashed with UnboundLocalError on `entries` (#116 set it only where items
    were shaped). Every path of a rota schedule of shape `ticket` reaches the
    keeper's health with it; and a crash in our own planning step is said as
    that, by its type, never as the model's silence."""

    def run_plan(self, raw_items, ok=True, tracker=True):
        keeper = schedules.parse("project-keeper", KEEPER)
        answer = "# Projects\n\nAll well.\n" + (("\n```json\n" + json.dumps(raw_items) + "\n```\n") if raw_items else "")
        seen = {}

        def keeper_items(raw, items, cfg, entries, scheduled):
            seen.update(raw=raw, entries=entries, scheduled=scheduled)
            return items, {}

        tmp = mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(sched, "setup", lambda: (mock.Mock(people=["alice"]), keeper, 0)), \
                mock.patch.object(sched.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(sched, "load_result", lambda: (answer, {"ok": ok, "error": "" if ok else "the run failed"})), \
                mock.patch.object(sched, "archived_projects", lambda: [{"project": "tool"}]), \
                mock.patch.object(sched, "keeper_items", keeper_items), \
                mock.patch.object(sched, "cite", lambda cfg, digest, notes, *a: (digest, notes)), \
                mock.patch.object(sched, "shaped_tracker_items", lambda *a, **k: ([], [], [])), \
                mock.patch.object(sched, "keeper_sources", lambda entries, cfg: None), \
                mock.patch.object(sched, "filed_titles", lambda cfg, notes: []), \
                mock.patch.object(sched.trackeritems, "target", lambda cfg: object() if tracker else None), \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            self.assertEqual(sched.plan_tickets(), 0)
        return seen

    def test_a_failed_run_an_answer_with_no_items_and_no_tracker_all_plan(self):
        item = [{"repo": "tool", "title": "Tag the overdue release of the CLI", "body": "x"}]
        for name, kwargs in (("the run failed", {"raw_items": item, "ok": False}), ("no tracker items asked", {"raw_items": []}),
                             ("no tracker named", {"raw_items": item, "tracker": False})):
            seen = self.run_plan(**kwargs)
            self.assertEqual((seen["entries"], seen["scheduled"]), ([{"project": "tool"}], []), name)

    def test_a_crash_in_planning_is_said_as_ours_by_its_type(self):
        tmp = mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(sched, "plan_tickets", mock.Mock(side_effect=UnboundLocalError("cannot access local variable 'entries'"))), \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            with self.assertRaises(UnboundLocalError):
                sched.plan_tickets_or_say()
            said = sched.read_json(sched.temp("schedule-file", sched.PLANNING_FAILED))
            told = sched.planned_result({})
        self.assertEqual(said, {"type": "UnboundLocalError"}, "the type, never the text")
        self.assertIn("the engine's own planning step failed (UnboundLocalError)", told["error"])
        self.assertNotIn("before Claude answered", told["error"])
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": mkdtemp()}):
            self.assertIn("before Claude answered", sched.planned_result({})["error"], "with no crash, as before")
