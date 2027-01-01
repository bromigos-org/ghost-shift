"""Builders' pull requests (agentlib/builderprs.py; docs/how-it-works.md,
"Builders' pull requests"; orchestrator plan P2-1): a builder's pull request
with the review label gets another family's verdict on its head and merges on
green; the merge refuses a moved head and waits for every run; the control
repository's closed and gated paths stay a person's; a lab config change that
needs engine code waits for the pin."""

import contextlib
import dataclasses
import re
import unittest
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, SHA2, TIP, FakeGitHub

import act
from agentlib import builderprs, config, github, ledgerread, markers, mergequeue, planner
from agentlib.forgechecks import ForgeChecks
from test_forge_read import Asked, pull as forge_pull
from test_forge_tickets import HOME, given, label, ticket

BUILDER = "buildbot"
BUSINESS = fx.BUSINESS + "builders:\n  logins: [buildbot]\n  label: builder-review\n  family: claude\n"
OTHER = "d" * 40


def cfg(gated=False):
    text = BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n") if gated else BUSINESS
    return config.parse(text)


def plan(gh, c=None):
    return planner.build_plan(c or cfg(), gh, NOW, 2)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def waits(p, repo, number):
    return [w for w in p["waiting"] if w["repo"] == repo and w["number"] == number]


def queued(on=True, name="app"):
    return mock.patch.object(planner._Planner, "merge_queue", lambda self, repo: on and repo == name)


@contextlib.contextmanager
def wrote(lines, workflow="review-report.yml"):
    """These Reviews lines were written on the lab's forge, by runs of `workflow` (one for all, or one for each) the broker started for what their names say:
    learned as the engine learns it, from the store's own word (ledgerread.learn_forge_runs)."""
    kept = []
    for n, line in enumerate(lines):
        issue, run = (int(re.search(rf" {name}=([0-9]+)", line["body"])[1]) for name in ("issue", "run"))
        name = fx.RUN_INFOS[run]["display_title"]
        started = {"repository": f"{fx.ORG}/{fx.CONTROL}", "name": name, "about": {"repo": markers.parse_run_name(name)["repo"], "issue": issue}}
        kept.append({"key": f"st-{n:032x}", "at": line["created_at"], "writer": {"place": "forge", "run": run, "workflow": workflow if isinstance(workflow, str) else workflow[n], "started": started}})
    with mock.patch.object(github, "FORGE_RUNS", {}):
        ledgerread.learn_forge_runs(fx.CONTROL, {"reviews": {"lines": kept}})
        yield


class Settings(unittest.TestCase):
    def test_parsed_with_defaults(self):
        found = builderprs.parse({"logins": ["buildbot"]})
        self.assertEqual((found.logins, found.label, found.family), (("buildbot",), "builder-review", "claude"))
        self.assertIsNone(builderprs.parse(None))
        self.assertEqual(cfg().builders.logins, ("buildbot",))
        self.assertIsNone(fx.cfg().builders, "without the block builders' pull requests stay a person's")

    def test_shapes_refused(self):
        for bad in ({"logins": []}, {"logins": ["x[bot]"]}, {"logins": ["ok"], "family": "other"}, {"logins": ["ok"], "extra": 1}, ["x"]):
            with self.assertRaises(ValueError, msg=bad):
                builderprs.parse(bad)

    def test_a_builder_is_never_the_bot_or_a_person_whose_words_count(self):
        for login in ("alice", '"acme-agent[bot]"'):
            with self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS + f"builders:\n  logins: [{login}]\n")


class Needs(unittest.TestCase):
    def test_only_dependency_lines_count(self):
        body = ("Raises the broker's observe limit.\n\nContext: control#100 started this.\n"
                "Needs acme/control#2811 pinned in the lab\n- depends on https://github.com/acme/control/pull/2812\n"
                "Needs engine: 0123abc\nAfter control@89abcdef0\n")
        self.assertEqual(builderprs.engine_needs(body, "acme", "control"), ([2811, 2812], ["0123abc", "89abcdef0"]))
        self.assertEqual(builderprs.engine_needs("Follow-up of control#5.", "acme", "control"), ([], []))
        self.assertEqual(builderprs.engine_needs("needs othercontrol#5", "acme", "control"), ([], []))

    def test_charts_and_pins(self):
        self.assertEqual(builderprs.touched_charts(["helm/agent-broker/values.yaml", "helm/x", "docs/a.md", "helm/lead/templates/d.yaml"]),
                         ["agent-broker", "lead"])
        self.assertEqual(builderprs.pins_in('image:\n  repository: ghcr.io/acme/agent-broker\n  tag: "sha-0123abcd"\n  digest: "sha256:00"\n'), ["0123abcd"])


class PlanBuilder(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.c = cfg()

    def pull(self, repo="app", number=12, labels=("builder-review",), user=BUILDER, **kw):
        pull = self.gh.add_pull(repo, number, 0, labels=labels, user=user, ref="builder/feature", **kw)
        pull["labels"] = [{"name": label} for label in labels]
        pull["title"] = "Make the thing"
        pull["body"] = kw.get("body", "What it does.")
        self.gh.checks[(repo, pull["head"]["sha"])] = [fx.check()]
        return pull

    def verdict(self, repo="app", number=12, sha=SHA, verdict="approve", risk="low", base=TIP, error="", at=None):
        line = fx.ledger(repo, 0, sha, verdict, risk, error=error, base=base, run=fx.review_run(repo, number, sha), at=at)
        self.gh.state_issue("Reviews", 2, [line])
        return line

    def test_green_with_no_verdict_starts_another_familys_review(self):
        self.pull()
        (review,) = actions(plan(self.gh, self.c), "review")
        self.assertEqual((review["repo"], review["pr"], review["sha"], review["author_family"], review["task_hash"]), ("app", 12, SHA, "", ""))
        self.assertEqual(actions(plan(self.gh, self.c), "builder_merge"), [])

    def test_a_file_that_decides_who_may_approve_there_waits_for_a_person(self):
        for path, merges in (("who/rules.py", 0), ("src/a.py", 1)):
            with self.subTest(path=path):
                self.setUp()
                self.pull()
                self.verdict()
                self.gh.searches = {f"repos/{fx.ORG}/app/compare/main...{SHA}": {"status": "ahead", "files": [{"filename": path}]}}
                p = plan(self.gh, dataclasses.replace(self.c, review_person_merges={"app": ("who/rules.py",)}))
                self.assertEqual(len(actions(p, "builder_merge")), merges)
                if not merges:
                    (wait,) = waits(p, "app", 12)
                    self.assertEqual(wait["kind"], "person-merge")
                    self.assertIn("decides who may approve", wait["why"])

    def test_a_review_the_labs_forge_cannot_run_yet_waits(self):
        self.pull()
        c = config.parse(BUSINESS + "forge_runs:\n  app: [work]\n")
        p = plan(self.gh, c)
        self.assertEqual((actions(p, "review"), [w["why"] for w in waits(p, "app", 12)]), ([], ["reviews wait: not on the forge yet"]))

    def test_without_the_label_or_the_block_nothing_happens(self):
        self.pull(labels=())
        self.assertEqual(actions(plan(self.gh, self.c), "review"), [])
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.pull()
        self.assertEqual(actions(plan(self.gh, fx.cfg()), "review"), [], "no `builders`: a person's, as before")

    def test_someone_elses_pull_request_with_the_label_is_left_alone(self):
        self.pull(user="mallory")
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "review") + actions(p, "builder_merge"), [])
        self.assertEqual(waits(p, "app", 12)[0]["kind"], "ignored")

    def test_waits_for_every_run_and_for_green(self):
        self.pull()
        self.gh.sha_runs[("app", SHA)] = [{"id": 5, "name": "slow", "status": "queued", "conclusion": None}]
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "review"), [])
        self.assertEqual(waits(p, "app", 12)[0]["kind"], "checks")
        self.gh.sha_runs[("app", SHA)] = []
        self.gh.checks[("app", SHA)] = [fx.check(conclusion="failure")]
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "review"), [])
        self.assertIn("red on", waits(p, "app", 12)[0]["why"])

    def test_cancelled_checks_are_not_red(self):
        self.pull()
        self.gh.checks[("app", SHA)] = [fx.check(conclusion="cancelled")]
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "review") + actions(p, "builder_merge") + actions(p, "work"), [])
        (wait,) = waits(p, "app", 12)
        self.assertEqual(wait["kind"], "checks")
        self.assertIn("its checks were cancelled (tests)", wait["why"])

    def test_a_check_that_never_got_a_machine_starts_again_by_itself(self):
        """bromigOS#937, 2026-12-26: the job was `cancelled`, its run a `failure`, and the builder was told to mend it."""
        self.pull()
        self.gh.checks[("app", SHA)] = [fx.check("lint", id=2), {**fx.check("mac", conclusion="cancelled"), "completed_at": fx.ago(minutes=20)}]
        for one in self.gh.checks[("app", SHA)]:
            one["check_suite"] = {"id": 77}
        self.gh.sha_runs[("app", SHA)] = [{"id": 5, "name": "standalone", "status": "completed", "conclusion": "failure", "check_suite_id": 77,
                                           "run_started_at": fx.ago(minutes=40), "updated_at": fx.ago(minutes=20)}]
        with mock.patch.object(planner._Planner, "stall_on", lambda self: True):         # policy.yml `unstick:`, as in the lab
            p = plan(self.gh, self.c)
        (again,) = actions(p, "stall")
        self.assertEqual((again["pr"], again["sha"], again["shape"], again["step"]), (12, SHA, "cancelled", "rerun"))
        self.assertEqual([wait["kind"] for wait in waits(p, "app", 12)], ["checks"])
        self.assertEqual(actions(p, "review") + actions(p, "builder_merge"), [])

    def test_approved_and_green_merges_pinned_to_the_head(self):
        self.pull()
        self.verdict()
        (merge,) = actions(plan(self.gh, self.c), "builder_merge")
        self.assertEqual((merge["repo"], merge["pr"], merge["sha"], merge["queue"], merge["base"]), ("app", 12, SHA, False, "main"))
        with queued():
            (merge,) = actions(plan(self.gh, self.c), "builder_merge")
        self.assertTrue(merge["queue"])

    def test_one_the_merge_queue_took_out_red_is_the_builders_never_queued_again(self):
        self.pull()
        self.verdict()
        self.gh.comment_map[("app", 12)] = [
            fx.comment(mergequeue.record("enqueue", sha=SHA), at=fx.ago(minutes=40), id=1),
            fx.comment(mergequeue.record("dequeued", sha=SHA, reason="checks failed on its queue commit 44444444: CI ok=FAILURE"), user=fx.OWNER, at=fx.ago(minutes=5), id=2)]
        with queued():
            p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        (wait,) = waits(p, "app", 12)
        self.assertEqual(wait["kind"], "builder")
        self.assertIn("CI ok=FAILURE", wait["why"])

    def test_one_opened_on_the_lab_forge(self):
        """A builder's account there has a number; the business says whose it is (`sessions.forge_people`), and its login says nothing."""
        number = 100012
        path, at = f"repos/acme/app/pulls/{number}", f"repos/acme/app/issues/{number}"
        theirs = {**forge_pull(number, ref="builder/feature"), "user": {"login": "somebody", "id": 7}, "labels": [label(5, "builder-review")]}
        theirs["head"]["sha"] = SHA
        asked = given(1, theirs["labels"][0], who=7)
        for people, kind in (({7: BUILDER}, "review"), ({8: BUILDER}, ""), ({}, "")):
            self.gh = FakeGitHub()
            self.gh.add_repo("app")
            read = ForgeChecks(Asked({path: (200, theirs), f"{at}/timeline": (200, [asked], 1)}), "acme", people=people).pull("acme", "app", number)
            self.pull(number=number)
            self.gh.pulls[("app", number)] = read
            self.gh.branch_checks = lambda _org, repo, sha, branch: (self.gh.checks[(repo, sha)] if branch == "builder/feature" else [], [], [])
            p = plan(self.gh, self.c)
            self.assertEqual([a["pr"] for a in actions(p, "review")], [number] if kind else [], people)
            if kind:
                with wrote([self.verdict(number=number)]):
                    self.assertEqual([(a["pr"], a["sha"]) for a in actions(plan(self.gh, self.c), "builder_merge")], [(number, SHA)])
                self.assertEqual(actions(plan(self.gh, self.c), "builder_merge"), [], "no review run on the forge wrote it")
            else:
                self.assertIn("opened by somebody@forge", waits(p, "app", number)[0]["why"])

    def test_a_job_s_own_label_asks_for_no_review_there(self):
        """Any job may put one on its repository's pull requests, or make one of that name (agentlib/forgetickets.py)."""
        number, theirs = 100012, label(5, "builder-review")
        for what, rows in ((theirs, [given(1, theirs, who=-2)]), (label(6, "builder-review", org=False), [given(1, label(6, "builder-review", org=False), who=7)])):
            found = {**forge_pull(number, ref="builder/feature"), "user": {"login": "somebody", "id": 7}, "labels": [what]}
            asked = Asked({f"repos/acme/app/pulls/{number}": (200, found), f"repos/acme/app/issues/{number}/timeline": (200, rows, 1)})
            self.assertEqual(ForgeChecks(asked, "acme", people={7: BUILDER}).pull("acme", "app", number)["labels"], [])

    def test_on_the_forge_who_opened_it_counts_and_no_label_makes_it_a_builders(self):
        """Approved and green, on the lab's forge: a builder's lands whatever a job did to its label, since it can set none itself; no
        label, the organisation's own included, brings in what somebody else opened. What a job did is still said."""
        number, theirs, renamed = 100012, label(5, "builder-review"), label(6, "builder-review", org=False)
        ways = ((theirs, 7, None), (renamed, 7, "its `builder-review` is this repository's own label"), (theirs, -2, "a job put `builder-review` on"))
        ran = [{"id": 5, "name": "lab-checks.yml", "status": "completed", "conclusion": "success"}]
        for opener, merges in ((7, True), (8, False)):
            for what, who, said in ways:
                with self.subTest(opener=opener, said=said):
                    self.gh = FakeGitHub()
                    self.gh.add_repo("app")
                    of = {"user": {"login": "somebody", "id": opener}, "labels": [what]}
                    found = {**forge_pull(number, ref="builder/feature"), **of}
                    found["head"]["sha"] = SHA
                    item, at = ticket(number, **of, pull_request={"merged": False, "merged_at": None, "draft": False}, updated_at=fx.ago(hours=1)), f"repos/acme/app/issues/{number}"
                    forge = ForgeChecks(Asked({"repos/acme/app": (200, HOME), "repos/acme/app/issues": (200, [item], 1), f"repos/acme/app/pulls/{number}": (200, found),
                                               f"{at}/timeline": (200, [given(1, what, who=who)], 1)}), "acme", people={7: BUILDER}, now=lambda: NOW)
                    self.pull(number=number)
                    self.gh.branch_checks = lambda *_a: ([], [], ran)
                    self.gh.items["app"], self.gh.pulls[("app", number)] = forge.open_items("acme", "app"), forge.pull("acme", "app", number)
                    with wrote([self.verdict(number=number)]):
                        p = plan(self.gh, self.c)
                    self.assertEqual([(a["pr"], a["sha"]) for a in actions(p, "builder_merge")], [(number, SHA)] if merges else [], waits(p, "app", number))
                    self.assertEqual([said in row["said"] for row in p.get("job_labels", [])], [True] if said else [])

    def test_a_verdict_for_another_head_counts_for_nothing(self):
        self.pull(sha=SHA2)
        self.verdict(sha=SHA)
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        (review,) = actions(p, "review")
        self.assertEqual(review["sha"], SHA2)

    def test_changes_asked_wait_for_the_builder(self):
        self.pull()
        self.verdict(verdict="request_changes", risk="medium")
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge") + actions(p, "review"), [])
        self.assertIn("asked for changes", waits(p, "app", 12)[0]["why"])

    def test_unavailable_is_tried_again_after_the_wait(self):
        self.pull()
        self.verdict(verdict="unavailable", risk="unknown", error="error", at=fx.ago(minutes=5))
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "review"), [])
        self.assertIn("unavailable", waits(p, "app", 12)[0]["why"])

    def test_a_moved_base_without_the_queue_is_reviewed_again(self):
        self.pull()
        self.verdict(base=OTHER)
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        (review,) = actions(p, "review")
        self.assertIn("moved", review["why"])
        with queued():
            self.assertEqual(len(actions(plan(self.gh, self.c), "builder_merge")), 1, "the queue tests it on the new tip")

    def test_conflicts_and_drafts_wait(self):
        self.pull(mergeable=False)
        self.verdict()
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        self.assertIn("conflicts", waits(p, "app", 12)[0]["why"])

    def test_a_closed_path_in_the_control_repository_waits_for_a_person_without_the_rule_of_two(self):
        self.c = cfg(gated=True)
        self.gh.add_repo("control")
        self.pull(repo="control")
        self.verdict(repo="control")
        self.gh.searches = {f"repos/acme/control/compare/main...{SHA}": {"status": "ahead", "files": [{"filename": "scripts/agentlib/planner.py"}]}}
        p = plan(self.gh, self.c)
        self.assertEqual(actions(p, "builder_merge"), [])
        (wait,) = waits(p, "control", 12)
        self.assertEqual(wait["kind"], "person-merge")
        self.gh.searches = {f"repos/acme/control/compare/main...{SHA}": {"status": "ahead", "files": [{"filename": "docs/new.md"}]}}
        (merge,) = actions(plan(self.gh, self.c), "builder_merge")
        self.assertTrue(merge["queue"], "in the control repository the engine only queues")


class NeedLinesAfterABlankLine(unittest.TestCase):
    def test_a_need_line_after_a_paragraph_is_read(self):
        # Until 2026-12-14 `^\s*` ran from the blank line before it, so the line read was empty.
        self.assertEqual(builderprs.engine_needs("What it does.\n\nNeeds control#2811 in the lab.\n", "acme", "control"), ([2811], []))
        self.assertEqual(builderprs.engine_needs("Intro\n\n- Needs engine: 0123abcd\n", "acme", "control"), ([], ["0123abcd"]))


class LabWaitsForEngine(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("lab", default_branch="master")
        pull = self.gh.add_pull("lab", 30, 0, labels=("builder-review",), user=BUILDER, ref="builder/limit", base="master")
        pull["labels"] = [{"name": "builder-review"}]
        pull["title"], pull["body"] = "Raise the observe limit", "Needs control#2811 in the lab."
        self.gh.checks[("lab", SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("lab", 0, SHA, "approve", "low", run=fx.review_run("lab", 30, SHA))])
        self.gh.tips["lab"] = TIP
        self.gh.searches = {f"repos/acme/lab/compare/master...{SHA}": {"status": "ahead", "files": [{"filename": "helm/agent-broker/values.yaml"}]}}
        self.gh.pulls[("control", 2811)] = {"number": 2811, "merged_at": None, "merge_commit_sha": None}
        self.gh.contents[("lab", "master", "helm/agent-broker/values.yaml")] = 'repository: ghcr.io/acme/agent-broker\ntag: "sha-1111111"\n'
        engine = SimpleNamespace(lab_charts=(("agent-broker", ("broker/**",)),))
        self.patches = [mock.patch.object(planner._Planner, "lab_repo", lambda self: "lab"),
                        mock.patch.object(planner._Planner, "project_registry", lambda self: SimpleNamespace(projects=(), get=lambda name: engine if name == "control" else None))]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_waits_while_the_engine_change_is_not_merged(self):
        p = plan(self.gh)
        self.assertEqual(actions(p, "builder_merge"), [])
        (wait,) = waits(p, "lab", 30)
        self.assertEqual(wait["kind"], "engine-pin")
        self.assertIn("has not merged", wait["why"])

    def test_waits_until_the_pin_contains_it_then_merges(self):
        self.gh.pulls[("control", 2811)] = {"number": 2811, "merged_at": fx.ago(hours=1), "merge_commit_sha": OTHER}
        p = plan(self.gh)
        self.assertEqual(actions(p, "builder_merge"), [])
        self.assertIn("does not contain it yet", waits(p, "lab", 30)[0]["why"])
        self.gh.compares = {("control", OTHER, "1111111"): "ahead"}
        (merge,) = actions(plan(self.gh), "builder_merge")
        self.assertEqual((merge["repo"], merge["sha"], merge["base"]), ("lab", SHA, "master"))

    def test_a_change_outside_the_engines_charts_does_not_wait(self):
        self.gh.searches = {f"repos/acme/lab/compare/master...{SHA}": {"status": "ahead", "files": [{"filename": "helm/plane/values.yaml"}]}}
        self.assertEqual(len(actions(plan(self.gh), "builder_merge")), 1)


class GhostLabWaitsForEngine(LabWaitsForEngine):
    """The same hold for a ghost's lab pull request (the coordinator, 2026-12-14:
    every pull request on the lab's repository, ghosts' included): approved,
    green and mergeable, it still merges only once the lab's pinned engine
    image has the engine change it says it needs."""

    def setUp(self):
        super().setUp()
        self.gh = FakeGitHub()
        self.gh.add_repo("lab", default_branch="master")
        self.gh.add_issue("lab", 7)
        pull = self.gh.add_pull("lab", 31, 7, base="master")
        pull["body"] = "Closes #7.\n\nNeeds control#2811 in the lab."
        self.gh.checks[("lab", pull["head"]["sha"])] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("lab", 7, SHA, "approve", "low")])
        self.gh.tips["lab"] = TIP
        self.gh.searches = {f"repos/acme/lab/compare/master...{SHA}": {"status": "ahead", "files": [{"filename": "helm/agent-broker/values.yaml"}]}}
        self.gh.pulls[("control", 2811)] = {"number": 2811, "merged_at": None, "merge_commit_sha": None}
        self.gh.contents[("lab", "master", "helm/agent-broker/values.yaml")] = 'repository: ghcr.io/acme/agent-broker\ntag: "sha-1111111"\n'

    def test_waits_while_the_engine_change_is_not_merged(self):
        p = plan(self.gh)
        self.assertEqual(actions(p, "merge"), [])
        (wait,) = waits(p, "lab", 31)
        self.assertEqual(wait["kind"], "engine-pin")
        self.assertIn("has not merged", wait["why"])

    def test_waits_until_the_pin_contains_it_then_merges(self):
        self.gh.pulls[("control", 2811)] = {"number": 2811, "merged_at": fx.ago(hours=1), "merge_commit_sha": OTHER}
        p = plan(self.gh)
        self.assertEqual(actions(p, "merge"), [])
        self.assertIn("does not contain it yet", waits(p, "lab", 31)[0]["why"])
        self.gh.compares = {("control", OTHER, "1111111"): "ahead"}
        (merge,) = actions(plan(self.gh), "merge")
        self.assertEqual((merge["repo"], merge["pr"], merge["sha"]), ("lab", 31, SHA))

    def test_a_change_outside_the_engines_charts_does_not_wait(self):
        self.gh.searches = {f"repos/acme/lab/compare/master...{SHA}": {"status": "ahead", "files": [{"filename": "helm/plane/values.yaml"}]}}
        self.assertEqual(len(actions(plan(self.gh), "merge")), 1)

    def test_no_need_line_reads_nothing_more(self):
        self.gh.pulls_by_repo = None
        self.gh.items["lab"][-1]["body"] = "Closes #7."
        self.gh.pulls[("lab", 31)]["body"] = "Closes #7."
        self.gh.searches = {}
        self.assertEqual(len(actions(plan(self.gh), "merge")), 1, "without a need line its files are not read for this")


class LabNeeds(unittest.TestCase):
    """The lines by which an engine pull request says that it needs a lab change first."""

    def needs(self, body):
        return builderprs.lab_needs(body, "acme", "lab")

    def test_a_line_that_starts_with_needs_names_it(self):
        self.assertEqual(self.needs("What it does.\n\nNeeds lab#30.\n- **Depends on** acme/lab#31\nRequires https://github.com/acme/lab/pull/32\n"), [30, 31, 32])

    def test_what_is_quoted_commented_or_shown_as_an_example_does_not_count(self):
        for body in ("> Needs lab#30", "<!-- write here:\nNeeds lab#30\n-->", "```\nNeeds lab#30\n```", "~~~text\nNeeds lab#30\n~~~\n", "Say `Needs lab#30` for that.",
                     "It works without lab#30.", "Needs control#30.", "Needs mylab#30", "Needs other/lab#30"):
            self.assertEqual(self.needs(body), [], body)
        self.assertEqual(self.needs("```\nNeeds lab#30\n```\nNeeds lab#31"), [31], "a real line after an example counts")
        self.assertEqual(self.needs("<!-- never closed\nNeeds lab#30"), [30], "in doubt it waits")

    def test_the_change_that_goes_first_does_not_wait_for_the_one_after_it(self):
        self.assertEqual(self.needs("**After it lands:** lab#30 goes live with the first pin.\nPairs with lab#31."), [])


class EngineWaitsForLab(unittest.TestCase):
    """A builder's engine change that needs a lab change isn't queued before the lab runs it."""

    kind, number, issue = "builder_merge", 40, 0

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("control")
        self.the_pull("Closes the gap.\n\nNeeds lab#30.")
        self.gh.tips["control"] = TIP
        self.gh.searches = {f"repos/acme/control/compare/{base}...{SHA}": {"status": "ahead", "files": [{"filename": "docs/new.md"}]} for base in ("main", TIP)}
        for name, does in (("lab_repo", lambda self: "lab"), ("merge_queue", lambda self, name: name == "control")):
            patch = mock.patch.object(planner._Planner, name, does)
            patch.start()
            self.addCleanup(patch.stop)

    def the_pull(self, body):
        pull = self.gh.add_pull("control", self.number, self.issue, labels=("builder-review",), user=BUILDER, ref="builder/reads")
        pull["labels"] = [{"name": "builder-review"}]
        pull["title"], pull["body"] = "Read the new service", body
        self.gh.checks[("control", SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("control", 0, SHA, "approve", "low", run=fx.review_run("control", self.number, SHA))])

    def says(self, body):
        self.gh.pulls[("control", self.number)]["body"] = body

    def lab(self, merged=None, state="open", body="", said=None):
        self.gh.pulls[("lab", 30)] = {"number": 30, "state": state, "merged_at": merged, "merge_commit_sha": OTHER if merged else None, "body": body}
        self.gh.status_lists = {("lab", OTHER): [] if said is None else [
            {"context": "lab/verify", "state": said, "description": "4 checks", "creator": {"login": "github-actions[bot]"}, "target_url": "https://github.com/acme/lab/actions/runs/9"}]}

    def held(self, kind):
        p = plan(self.gh, cfg(gated=True))
        self.assertEqual(actions(p, self.kind), [])
        (wait,) = waits(p, "control", self.number)
        self.assertEqual(wait["kind"], kind)
        return p, wait["why"]

    def goes(self):
        p = plan(self.gh, cfg(gated=True))
        (merge,) = actions(p, self.kind)
        self.assertEqual((merge["repo"], merge["pr"], merge["sha"], merge["queue"]), ("control", self.number, SHA, True))
        self.assertEqual(actions(p, "note"), [])

    def test_it_waits_until_the_lab_runs_it_then_goes_on_by_itself(self):
        self.lab()
        self.assertIn("lab#30, which has not merged", self.held("lab-live")[1])
        self.lab(merged=fx.ago(minutes=10), state="closed")
        self.assertIn("once the lab runs that change", self.held("lab-live")[1])
        self.lab(merged=fx.ago(minutes=10), state="closed", said="pending")
        self.held("lab-live")
        self.lab(merged=fx.ago(minutes=10), state="closed", said="success")
        self.goes()

    def test_a_merge_from_before_the_labs_check_counts_as_running(self):
        self.lab(merged=fx.ago(hours=3), state="closed")
        self.goes()

    def test_a_merge_that_cannot_be_read_whole_waits(self):
        for odd in ({"merge_commit_sha": None}, {"merge_commit_sha": ""}, {"merged_at": "yesterday"}):
            with self.subTest(odd):
                self.lab(merged=fx.ago(hours=3), state="closed")
                self.gh.pulls[("lab", 30)].update(odd)
                self.assertIn("could not be read", self.held("lab-live")[1])

    def test_only_the_labs_own_word_counts(self):
        self.lab(merged=fx.ago(minutes=10), state="closed", said="success")
        self.gh.status_lists[("lab", OTHER)][0]["creator"]["login"] = "somebody"
        self.held("lab-live")

    def test_what_will_never_come_is_told_once(self):
        never = {"closed without being merged": dict(state="closed"),
                 "check of it failed": dict(state="closed", merged=fx.ago(minutes=30), said="failure"),
                 "stopped looking": dict(state="closed", merged=fx.ago(hours=30), said="error"),
                 "each waits for the other": dict(body="Needs control#40.")}
        for words, lab in never.items():
            with self.subTest(words):
                self.lab(**lab)
                self.gh.comment_map.pop(("control", self.number), None)
                p, why = self.held("lab-gone")
                self.assertIn(words, why)
                (note,) = actions(p, "note")
                self.assertEqual((note["repo"], note["number"]), ("control", self.number))
                self.assertIn(words, note["comment"])
                self.gh.comment_map[("control", self.number)] = [{"user": {"login": "somebody"}, "body": note["comment"]}]
                self.assertEqual(len(actions(self.held("lab-gone")[0], "note")), 1, "someone else's comment isn't the system's")
                self.gh.comment_map[("control", self.number)] = [{"user": {"login": fx.BOT}, "body": note["comment"]}]
                self.assertEqual(actions(self.held("lab-gone")[0], "note"), [], "told once")

    def test_an_unknown_change_is_told_and_an_unread_one_waits(self):
        def answer(status):
            def pull(owner, name, number):
                if name == "lab":
                    raise github.GitHubError(status, "GET", "pull", "no")
                return dict(self.gh.pulls[(name, number)])
            return mock.patch.object(self.gh, "pull", pull)
        with answer(404):
            self.assertIn("there is no pull request lab#30", self.held("lab-gone")[1])
        with answer(502):
            self.assertIn("could not be read", self.held("lab-live")[1])

    def test_without_such_a_line_the_lab_is_not_asked(self):
        self.says("Closes the gap.\n\n<!-- Needs lab#30 -->")
        self.goes()


class GhostEngineWaitsForLab(EngineWaitsForLab):
    """The same for a ghost's engine change."""

    kind, issue = "merge", 7

    def the_pull(self, body):
        self.gh.add_issue("control", 7)
        pull = self.gh.add_pull("control", self.number, 7)
        pull["body"] = "Closes #7.\n\n" + body
        self.gh.checks[("control", SHA)] = [fx.check()]
        self.gh.run_ledger(fx.started("control", 7))
        self.gh.state_issue("Reviews", 2, [fx.ledger("control", 7, SHA, "approve", "low")])


class ActBuilderMerge(unittest.TestCase):
    def setUp(self):
        self.write, self.control = FakeGitHub(), FakeGitHub()
        self.actor = act.Actor(cfg(), self.write, self.control, "main")
        pull = fx.pull(12, 0, user=BUILDER, ref="builder/feature")
        pull["labels"] = [{"name": "builder-review"}]
        pull["title"] = "Make the thing"
        self.write.pulls[("app", 12)] = pull
        self.write.checks[("app", SHA)] = [fx.check()]

    def action(self, **over):
        a = {"type": "builder_merge", "repo": "app", "pr": 12, "sha": SHA, "base": "main", "queue": False, "method": "squash",
             "title": "Make the thing", "why": "approved", "approved_run": 77}
        a.update(over)
        return a

    def test_merges_pinned_to_the_reviewed_head_with_the_systems_words(self):
        self.actor.run({"actions": [self.action()]})
        (merge,) = self.write.did("merge")
        self.assertEqual(merge[1:5], ("app", 12, SHA, "squash"))
        self.assertEqual(merge[5], "Make the thing (#12)")
        self.assertIn("reviewed at", merge[6])

    def test_nothing_merges_or_queues_on_github_for_a_repository_that_lives_elsewhere(self):
        """projects.yml `home`: on the forge, and just as well when nobody can tell."""
        from agentlib import projects
        for homes in (projects.parse("projects:\n  app:\n    status: active\n    about: A thing.\n    visibility: private\n    healthy: [bugs-triaged]\n    release_by: none\n    home: forge\n"), None):
            self.actor.homes = homes
            for queue in (False, True):
                self.actor.run({"actions": [self.action(queue=queue)]})
                self.assertEqual((self.write.did("merge"), self.write.did("add_labels")), ([], []))
                self.assertEqual(self.actor.results[-1][0], "merge skipped")
            self.actor.run({"actions": [{**self.action(), "type": "merge", "issue": 3}]})
            self.assertEqual(self.write.did("merge"), [])
            self.assertIn("projects.yml `home`", self.actor.results[-1][2])
            self.actor.run({"actions": [{**self.action(queue=True), "type": "merge", "issue": 3}]})
            self.assertEqual(self.write.did("add_labels"), [])
        self.assertEqual(self.actor.failed, 0)

    def test_the_tick_reads_the_homes_before_it_acts(self):
        from agentlib import projects
        for error in (projects.ProjectsError("torn"), ValueError("Exceeds the limit for integer string conversion")):
            with mock.patch.object(projects, "load_homes", side_effect=error):
                self.assertIsNone(act.homes_now())
        with mock.patch.object(act, "homes_now", return_value=None) as asked, mock.patch.object(act, "Actor") as made, mock.patch.object(act.runtime, "require_enabled"), \
                mock.patch.object(act.runtime, "require_control_repo"), mock.patch.object(act.runtime, "github_from_env"), mock.patch.object(act.config, "load", return_value=cfg()), \
                mock.patch.object(act.dispatchstatus, "save"), mock.patch("builtins.open", mock.mock_open(read_data='{"actions": []}')):
            made.return_value.configure_mock(failed=0, results=[], choice_outcomes=[], **{"summary.return_value": ""})
            act.main(["plan.json"])
        asked.assert_called_once()
        self.assertIsNone(made.return_value.homes)

    def test_a_moved_head_refuses(self):
        self.write.pulls[("app", 12)]["head"]["sha"] = SHA2
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.write.did("merge"), [])

    def test_a_check_that_turned_or_still_runs_refuses(self):
        self.write.checks[("app", SHA)] = [fx.check(status="in_progress", conclusion=None)]
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.write.did("merge"), [])
        self.write.checks[("app", SHA)] = [fx.check()]
        self.write.sha_runs[("app", SHA)] = [{"id": 9, "name": "late", "status": "in_progress", "conclusion": None}]
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.write.did("merge"), [], "every workflow run of the head must have finished")

    def test_the_label_off_or_another_author_refuses(self):
        self.write.pulls[("app", 12)]["labels"] = []
        self.actor.run({"actions": [self.action()]})
        self.write.pulls[("app", 12)]["labels"] = [{"name": "builder-review"}]
        self.write.pulls[("app", 12)]["user"] = {"login": "mallory"}
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.write.did("merge"), [])

    def test_queued_with_a_record_at_the_head(self):
        self.actor.run({"actions": [self.action(queue=True)]})
        self.assertEqual(self.write.did("merge"), [])
        self.assertEqual(self.write.did("add_labels"), [("add_labels", "app", 12, (mergequeue.LABEL,))])
        (rec,) = mergequeue.records(self.write.did("comment")[0][3])
        self.assertEqual((rec["sha"], rec["by"], rec["issue"], rec["title"]), (SHA, "tick", 0, "Make the thing (#12)"))

    def test_the_control_repository_never_merges_directly(self):
        pull = dict(self.write.pulls[("app", 12)])
        self.write.pulls[("control", 12)] = pull
        self.write.checks[("control", SHA)] = [fx.check()]
        self.write.files[("control", 12)] = [{"filename": "docs/a.md"}]
        self.actor.run({"actions": [self.action(repo="control")]})
        self.assertEqual(self.write.did("merge"), [])


class ReviewKnowsABuilder(unittest.TestCase):
    def test_builder_pull(self):
        import review
        pull = {"user": {"login": BUILDER}, "labels": [{"name": "builder-review"}]}
        self.assertTrue(review.builder_pull(cfg(), pull))
        self.assertFalse(review.builder_pull(fx.cfg(), pull), "no `builders`")
        self.assertFalse(review.builder_pull(cfg(), {**pull, "labels": []}))
        self.assertFalse(review.builder_pull(cfg(), {**pull, "user": {"login": "mallory"}}))
        self.assertEqual(review.NO_SCOPE.digest, "none")
        self.assertIn("builder", review.BUILDER_FACT)
        # bromigOS#729, 2026-12-22: sent back for this alone, by the rubric's "No linked issue means request_changes".
        self.assertIn("a missing linked issue is no reason to ask for changes", review.BUILDER_FACT)


class FetchABuildersPullRequest(unittest.TestCase):
    """review.py fetch on a builder's pull request: no ticket, issue 0, the
    pull request's own text is the task, and the reviewer is told so."""

    def setUp(self):
        import io
        import os
        import tempfile
        import review
        from agentlib import runtime
        from test_review_and_schedule import ENV
        self.review = review
        self.gh, self.control = FakeGitHub(), FakeGitHub()
        self.gh.add_repo("app")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        tokens = {"GH_TOKEN": self.gh, "CONTROL_TOKEN": self.control}
        for patch in (mock.patch.object(review.config, "load", lambda path=None: cfg()),
                      mock.patch.object(runtime, "github_from_env", lambda name: tokens[name]),
                      mock.patch.object(runtime, "summary", lambda text: None),
                      mock.patch.object(runtime, "set_output", lambda name, value: None),
                      mock.patch.object(runtime, "now", lambda: NOW),
                      mock.patch("sys.stdout", new_callable=io.StringIO),
                      mock.patch.dict(os.environ, dict(ENV, RUNNER_TEMP=tmp.name, IN_REPO="app", IN_PR="12", IN_SHA=SHA, IN_ACCOUNT="0"), clear=True)):
            patch.start()
            self.addCleanup(patch.stop)
        pull = dict(fx.pull(12, 0, user=BUILDER, ref="builder/feature"), title="Make the parser total", body="Handles empty input; tests added.")
        pull["labels"] = [{"name": "builder-review"}]
        self.gh.pulls[("app", 12)] = pull
        self.gh.diffs[("app", SHA)] = "diff --git a/p.py b/p.py\n+if not text: return []\n"

    def read(self, name):
        import os
        with open(os.path.join(self.tmp, "agent-review", name), encoding="utf-8") as handle:
            return handle.read()

    def test_reviewed_with_issue_zero_against_its_own_description(self):
        import json
        self.assertEqual(self.review.fetch(), 0)
        meta = json.loads(self.read("meta.json"))
        self.assertEqual((meta["skip"], meta["issue"], meta.get("builder")), ("", 0, True))
        prompt = self.read("prompt.md")
        self.assertIn("written by a builder", prompt)
        self.assertIn("Handles empty input; tests added.", prompt)
        self.assertNotIn("acceptance contract is not on record", prompt)

    def test_the_reviewer_reads_that_no_issue_is_owed_and_which_ticket_the_description_names(self):
        owed = "none is owed for a builder's pull request"
        for body, want in (("Handles empty input.", f"Linked issue: none, and {owed}.\n"),
                           ("Linked issue: ACME-7\n\nHandles empty input.", f"Linked issue: none in this repository, and {owed}; the description names ACME-7 in the company's tracker.\n"),
                           ("Text first.\r\nLinked issue: ACME-7\r\nMore.", "names ACME-7 in"),
                           # Nothing else of the author's words comes into the system's line.
                           ("Linked issue: ACME-7. Then more words.", f"Linked issue: none, and {owed}.\n"), ("Linked issue: words, not a number", f"Linked issue: none, and {owed}.\n"),
                           ("Linked issue: #12", f"Linked issue: none, and {owed}.\n"), (None, f"Linked issue: none, and {owed}.\n")):
            self.gh.pulls[("app", 12)]["body"] = body
            self.assertEqual(self.review.fetch(), 0)
            line = next(line for line in self.read("prompt.md").splitlines(keepends=True) if line.startswith("Pull request #12, head commit"))
            self.assertIn(want, line, body)
            self.assertNotIn("words", line)
        self.assertIn(self.review.BUILDER_FACT, self.read("prompt.md").split(line)[1], "the facts stand below it")

    def test_without_the_label_it_is_skipped(self):
        import json
        self.gh.pulls[("app", 12)]["labels"] = []
        self.review.fetch()
        self.assertIn("not an agent pull request", json.loads(self.read("meta.json"))["skip"])


if __name__ == "__main__":
    unittest.main()
