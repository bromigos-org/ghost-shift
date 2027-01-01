"""A builder's pull request on the lab's forge, from opened to asked for its
landing (agentlib/builderprs.py): ready without a label, its checks where its
branch is (forgechecks.py `branch_checks`), one approval, and two for a gated
file. The facts are a real Forgejo 15.0.13's (tests/forge_builders_proof.py)."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402
import act  # noqa: E402
import review  # noqa: E402
from agentlib import builderprs, github, homes, mergequeue, planner, pullkeys  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from fake_github import NOW, SHA, SHA2, TIP, FakeGitHub  # noqa: E402
from test_approvals import GATED, cfg as two, line as approved  # noqa: E402
from test_builder_prs import BUILDER, actions, cfg, waits, wrote  # noqa: E402
from test_forge_checks import FOLDER, RUNS, STATUSES, client, run, status  # noqa: E402
from test_forge_read import Asked  # noqa: E402
from test_homes import NeverAsked, as_forge, registry  # noqa: E402

THERE = RUNS.replace("acme/", "acme-work/")
HEAD = "a" * 40
LANE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mergequeue", "forge_main.py")


class ItsChecks(unittest.TestCase):
    def read(self, pushed, held=(), said=(), total=None):
        pushed = [{"prettyref": "builder/one", **{k: v for k, v in row.items() if k != "prettyref" or v != "main"}} for row in pushed]
        asked = Asked({**FOLDER, STATUSES: (200, list(said), len(said)), RUNS: (200, {"workflow_runs": list(held), "total_count": len(held)}),
                       THERE: (200, {"workflow_runs": list(pushed), "total_count": len(pushed) if total is None else total})})
        return planner.commit_state(client(asked), "acme", "app", HEAD, "", own="builder/one")

    def held(self, n=1, **more):
        return run(n, status="blocked", need_approval=True, trigger_event="pull_request", event="pull_request", **more)

    def test_the_runs_of_its_push_count_and_the_one_that_waits_for_a_yes_does_not(self):
        waiting = status(1, state="pending", said="Blocked by required conditions")
        self.assertEqual(self.read([run(7)], [self.held()], [waiting]), ("success", [], []))
        self.assertEqual(self.read([run(7, status="failure")], [self.held()], [waiting])[0], "failure")
        self.assertEqual(self.read([run(7, status="running")], [self.held()], [waiting])[0], "pending")
        self.assertEqual(self.read([run(7), run(8, status="waiting", workflow_id="more.yml")], [self.held()])[0], "pending")

    def test_without_a_push_there_is_no_check_whatever_the_rest_says(self):
        good = status(5, creator={"login": "nick", "id": 1}, context="lab / fine", target_url="")
        for pushed in ([], [run(7, trigger_event="pull_request", event="pull_request")], [run(7, commit_sha="b" * 40)], [run(7, prettyref="agent/issue-9")]):
            self.assertEqual(self.read(pushed, [run(1)], [good]), ("none", [], []), pushed)
        self.assertEqual(self.read([run(7)], [self.held()], [good])[0], "success")

    def test_what_the_home_says_against_it_still_counts(self):
        bad = status(5, state="failure", creator={"login": "nick", "id": 1}, context="lab / bad", target_url="")
        self.assertEqual(self.read([run(7)], [self.held()], [bad]), ("failure", ["lab / bad"], []))
        self.assertEqual(self.read([run(7)], [run(2, status="failure", trigger_event="pull_request", event="pull_request")])[0], "failure")

    def test_a_list_cut_short_or_a_forge_that_is_away_is_no_answer(self):
        with self.assertRaises(ForgeError):
            self.read([run(7)], total=2)
        asked = client(Asked({}))
        with mock.patch.object(type(asked), "_runs", side_effect=[([{"head_sha": HEAD, "event": "push", "head_branch": "b"}], True), ([], False)]):
            self.assertEqual(asked.branch_checks("acme", "app", HEAD, "b"), ([], [], []), "of the home's own runs only the newest hundred")
        with mock.patch.object(type(asked), "_runs", return_value=([{"head_sha": HEAD, "event": "push", "head_branch": "b"}], False)):
            self.assertEqual(asked.branch_checks("acme", "app", HEAD, "b"), ([], [], []))

        self.assertEqual(client(Asked({})).branch_checks("acme", "app", HEAD, ""), ([], [], []), "a branch nobody names")
        for status, said in ((404, ([], [], [])), (500, None)):
            with mock.patch.object(type(asked), "_runs", side_effect=ForgeError(status, "runs", "x")):
                if said is None:
                    self.assertRaises(ForgeError, asked.branch_checks, "acme", "app", HEAD, "b")
                else:
                    self.assertEqual(asked.branch_checks("acme", "app", HEAD, "b"), said, "a working copy that runs nothing has no checks")

    def test_a_run_of_the_same_number_on_the_other_side_hides_nothing(self):
        for there, here, want in (("success", "failure", "failure"), ("failure", "success", "failure"), ("success", "running", "pending"), ("running", "success", "pending")):
            self.assertEqual(self.read([run(7, status=there)], [run(7, status=here, trigger_event="pull_request", event="pull_request")])[0], want)

    def test_a_ghosts_own_is_judged_as_before(self):
        asked = Asked({**FOLDER, STATUSES: (200, [], 0), RUNS: (200, {"workflow_runs": [self.held()], "total_count": 1})})
        self.assertEqual(planner.commit_state(client(asked), "acme", "app", HEAD, "")[0], "failure")


class Sent(unittest.TestCase):
    def test_who_is_ready(self):
        there = {"place": pullkeys.FORGE, "user": {"login": BUILDER}, "labels": [], "draft": False}
        for change, sent, looked in (({}, True, True), ({"draft": True}, False, True), ({"draft": None}, False, True), ({"user": {"login": f"{BUILDER}@forge"}}, False, False),
                                     ({"user": None}, False, False), ({"place": None}, False, False), ({"place": "github"}, False, False),
                                     ({"user": {"login": "mallory"}, "labels": [{"name": "builder-review"}]}, False, True)):
            pull = {**there, **change}
            self.assertEqual((builderprs.sent(cfg().builders, cfg().bot_login, pull), builderprs.looked_at(cfg().builders, pull)), (sent, looked), change)
            self.assertEqual(review.builder_pull(cfg(), pull), sent, change)
        self.assertFalse(builderprs.sent(None, cfg().bot_login, there) or builderprs.looked_at(None, there))


class ItsOwnReview(unittest.TestCase):
    """On the forge an approval counts from a review run there alone, so a ghost's change gets one although the run
    that wrote it had it approved."""

    def ghosts(self, workflow, place=pullkeys.FORGE, verdict="approve", risk="low", run=None):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labeled_at=fx.ago(hours=1))
        gh.add_pull("app", 12, 7)["place"] = place
        gh.checks[("app", SHA)] = [fx.check()]
        gh.run_ledger(fx.started("app", 7))
        lines = [fx.ledger("app", 7, SHA, verdict, risk, at=fx.ago(minutes=30), run=run)]
        gh.state_issue("Reviews", 2, lines)
        with wrote(lines, workflow) if workflow else mock.patch.object(github, "FORGE_RUNS", {}):
            return planner.build_plan(fx.cfg(), gh, NOW, 2, ())

    def test_the_writing_runs_approval_starts_a_review_and_the_reviews_own_lands_it(self):
        for workflow in ("work-finish.yml", "review.yml", ""):
            found = self.ghosts(workflow)
            self.assertEqual((len(actions(found, "review")), actions(found, "merge")), (1, []), (workflow, waits(found, "app", 12)))
        found = self.ghosts("review-report.yml", run=fx.review_run("app", 12, SHA))
        self.assertEqual((actions(found, "review"), len(actions(found, "merge"))), ([], 1), waits(found, "app", 12))

    def test_a_refusal_from_before_the_move_counts_and_the_writing_runs_own_there_gets_a_review(self):
        for said in (dict(verdict="request_changes"), dict(risk="medium")):
            found = self.ghosts("", **said)
            self.assertEqual((actions(found, "review"), actions(found, "merge"), len(actions(found, "work"))), ([], [], 1), (said, waits(found, "app", 12)))
            found = self.ghosts("work-finish.yml", **said)
            self.assertEqual((len(actions(found, "review")), actions(found, "merge")), (1, []), (said, waits(found, "app", 12)))

    def test_a_fix_run_that_answered_without_a_commit_gets_one_review_and_no_next_writer(self):
        """The lines as the forge's runs write them: a review's no, then the yes of the fix run's own reviewer, by the chain's last run. On
        2026-12-28 the tick still sent writer after writer, for that yes is in no list of verdicts there."""
        rounds = fx.cfg(max_review_rounds=20, max_findings_rounds=20, max_no_progress_rounds=20)
        no, yes, again = fx.review_run("app", 12, SHA), fx.work_run("app", 7), fx.register(3_950_001, "review.yml", f"review app#12 {SHA}")

        def did(*said):
            gh = FakeGitHub()
            gh.add_repo("app")
            gh.add_issue("app", 7, labeled_at=fx.ago(hours=1))
            pull = gh.add_pull("app", 12, 7)
            pull["place"], gh.branch_pulls[("app", "agent/issue-7")] = pullkeys.FORGE, [pull]
            gh.checks[("app", SHA)] = [fx.check()]
            gh.run_ledger(fx.started("app", 7))
            lines = [fx.ledger("app", 7, SHA, verdict, "low", reasons=(why[0] if why else "notes.md:3: it is wrong",) if verdict != "approve" else ("Right.",), at=fx.ago(minutes=30 - 5 * n), run=ran)
                     for n, (verdict, ran, _file, *why) in enumerate(said)]
            gh.state_issue("Reviews", 2, lines)
            with wrote(lines, [one[2] for one in said]):
                return [a["type"] for a in planner.build_plan(rounds, gh, NOW, 2, ())["actions"] if a["type"] in ("work", "review", "merge", "stuck")]
        refused, answered = ("request_changes", no, "review-report.yml"), ("approve", yes, "work-finish.yml")
        self.assertEqual(did(refused), ["work"])
        self.assertEqual(did(refused, answered), ["review"])
        self.assertEqual(did(refused, answered, ("approve", again, "review-report.yml")), ["merge"])
        self.assertEqual(did(refused, answered, ("request_changes", again, "review-report.yml")), ["stuck"], "the same finding stands: VECTOR's")
        self.assertEqual(did(refused, answered, ("request_changes", again, "review-report.yml", "notes.md:9: another thing")), ["work"])
        self.assertEqual(did(refused, ("request_changes", yes, "work-finish.yml")), ["work"], "its own reviewer says no too")
        self.assertEqual(did(answered), ["review"], "and that yes alone still lands nothing")

    def test_on_github_the_writing_runs_approval_counts_as_before(self):
        found = self.ghosts("", place=pullkeys.GITHUB if hasattr(pullkeys, "GITHUB") else "github")
        self.assertEqual((actions(found, "review"), len(actions(found, "merge"))), ([], 1), waits(found, "app", 12))


class ThePlan(unittest.TestCase):
    def setUp(self):
        self.there = FakeGitHub()
        self.lines, self.checked, self.files, self.workflow = [], ("success", [], []), ["src/thing.py"], "review-report.yml"

    def plan(self, repo="app", draft=False, c=None):
        gh, c = self.there, c or cfg()
        gh.add_repo(repo)
        pull = gh.add_pull(repo, 12, 0, user=BUILDER, ref="builder/feature")
        pull.update(labels=[], title="Make the thing", body="What it does.", place=pullkeys.FORGE, draft=draft, user={"login": BUILDER})
        for item in gh.open_items(fx.ORG, repo):
            item.update(place=pullkeys.FORGE, draft=draft)
        listed = gh.open_items
        ran = {"success": [{"id": 5, "name": "lab-checks.yml", "status": "completed", "conclusion": "success"}], "none": [],
               **{end: [{"id": 5, "name": "lab-checks.yml", "status": "completed", "conclusion": end}] for end in ("failure", "cancelled")}}[self.checked[0]]
        there = as_forge(gh, branch_checks=lambda _self, *_a: ([], [], ran),
                         open_items=lambda _self, owner, name: [{**item, "place": pullkeys.FORGE, "draft": draft} for item in listed(owner, name)])
        near = FakeGitHub()
        for each in (near, gh):
            each.state_issue("Reviews", 2, self.lines)
        near.org_repos = lambda org: list(gh.org_repos(org))
        moved = {repo: "forge", fx.CONTROL: "forge" if repo == fx.CONTROL else "github"}
        by = homes.ByHome(near, there, registry(**moved), fx.ORG)
        with wrote(self.lines, self.workflow), mock.patch.object(planner._Planner, "compare_files", lambda *_a, **_k: (self.files, "")):
            found = planner.build_plan(c, by, NOW, 2, ())
        self.warned = found.get("warnings")
        return found

    def test_no_label_and_green_where_its_branch_is_starts_its_review(self):
        (start,) = actions(self.plan(), "review")
        self.assertEqual((start["repo"], start["pr"], start["sha"]), ("app", 12, SHA))

    def test_a_draft_and_one_with_no_checks_yet_wait_and_say_so(self):
        for state, draft, kind in (("success", True, "builder"), ("none", False, "checks"), ("failure", False, "builder")):
            self.setUp()
            self.checked = (state, [], [])
            found = self.plan(draft=draft)
            self.assertEqual((actions(found, "review"), waits(found, "app", 12)[0]["kind"]), ([], kind), state)

    def test_cancelled_checks_are_its_builders_to_start_again_by_a_push(self):
        """The broker starts no checks again but those of the engine's own pull requests: asked here, each try would be refused."""
        self.checked = ("cancelled", [], [])
        found = self.plan()
        (wait,) = waits(found, "app", 12)
        self.assertEqual((wait["kind"], actions(found, "stall"), actions(found, "review")), ("builder", [], []))
        self.assertIn("pushes again", wait["why"])

    def test_one_approval_asks_for_an_ordinary_changes_landing_whatever_main_did_since(self):
        self.lines = [fx.ledger("app", 0, SHA, "approve", "low", run=fx.review_run("app", 12, SHA), base="9" * 40)]
        found = self.plan()
        (land,) = actions(found, "builder_merge")
        self.assertEqual((land["repo"], land["pr"], land["sha"], land["queue"], actions(found, "review")), ("app", 12, SHA, True, []))
        self.setUp()
        self.lines = [fx.ledger("app", 0, SHA2, "approve", "low", run=fx.review_run("app", 12, SHA2))]
        found = self.plan()
        self.assertEqual((actions(found, "builder_merge"), len(actions(found, "review"))), ([], 1), "a push after an approval makes it count for nothing")

    def test_an_approval_no_review_on_the_forge_wrote_starts_one(self):
        self.lines, self.workflow = [fx.ledger("app", 0, SHA, "approve", "low", run=fx.review_run("app", 12, SHA))], "review.yml"
        found = self.plan()
        self.assertEqual((actions(found, "builder_merge"), len(actions(found, "review"))), ([], 1))

    def test_a_gated_a_closed_and_a_workflow_file_wait_for_two_and_who_may_approve_for_a_person(self):
        for files, line, want in (([GATED], approved(), ("builder_merge",)), ([GATED], approved(gate="", engine="gate"), ()), ([GATED], approved(said="request_changes"), ()),
                                  (["mergequeue/approvals.py", "scripts/agentlib/approvals.py"], approved(), ()), (["broker/broker.py"], approved(), ("builder_merge",)),
                                  ([".forgejo/workflows/lab-checks.yml"], approved(), ("builder_merge",)), ([".forgejo/workflows/lab-checks.yml"], approved(gate="", engine="gate"), ()),
                                  ([".forgejo/workflows/review-report.yml"], approved(), ())):
            self.setUp()
            self.files, self.lines = files, [line]
            found = self.plan(repo=fx.CONTROL, c=two())
            self.assertEqual(tuple(a["type"] for a in actions(found, "builder_merge")), want, (files, waits(found, fx.CONTROL, 12), self.warned))
            if want:
                self.assertEqual(actions(found, "builder_merge")[0]["writers"], ["claude"])


class ActLooksAgain(unittest.TestCase):
    """The lane puts its own tested commit on the branch and lands it seconds later: a plan made in between starts nothing."""

    def begun(self, home="forge", by="a builder", words="Make the thing", **now):
        write = FakeGitHub()
        write.add_pull("app", 12, 0, user=BUILDER, ref="builder/feature").update({"updated_at": fx.ago(minutes=1), **now})
        write.commit = lambda _org, _repo, sha: {"sha": sha, "commit": {"committer": {"name": by}, "message": words}}
        actor = act.Actor(cfg(), write, write, "main")
        with mock.patch.object(act.Actor, "there", lambda _self, _repo: home == "forge"), mock.patch.object(act.Actor, "on_forge", lambda *_a: True), \
                mock.patch.object(act.Actor, "ledger_start", return_value={}) as line, mock.patch.object(act.Actor, "start_run") as run_, mock.patch.object(act.runtime, "now", return_value=NOW):
            actor.review({"repo": "app", "pr": 12, "sha": SHA, "runner": "r", "account": 0, "why": "green, no verdict"})
        self.assertEqual(line.call_count, run_.call_count, "a line for each start, and none without one")
        return run_.call_count, [r[0] for r in actor.results]

    def test_only_an_open_one_still_at_that_head_is_reviewed(self):
        self.assertEqual(self.begun(), (1, ["started review"]))
        for now in (dict(state="closed", merged=True), dict(state="closed"), dict(head={"sha": SHA2})):
            self.assertEqual(self.begun(**now), (0, ["review skipped"]), now)

    def test_the_lanes_own_commit_is_landing_and_gets_no_review_unless_it_never_lands(self):
        lane = dict(by="merge queue", words=f"Make the thing\n\nLab-PR: forge:app!12\nReviewed-Head: {SHA2}")
        self.assertEqual(self.begun(**lane), (0, ["review skipped"]))
        for other in (dict(updated_at=fx.ago(minutes=16)), dict(updated_at=""), dict(by="a builder"), dict(words=lane["words"].replace("!12", "!13"))):
            self.assertEqual(self.begun(**{**lane, **other}), (1, ["started review"]), other)

    @unittest.skipUnless(os.path.isfile(LANE), "a business's copy has no merge queue")
    def test_its_words_are_the_lanes(self):
        """What the lane writes and what is looked for are the same (forge_main.py is no module of the engine's)."""
        with open(LANE, encoding="utf-8") as f:
            lane = f.read()
        self.assertIn(f'COMMITTER = {{"GIT_COMMITTER_NAME": "{mergequeue.FORGE_LANE_NAME}"', lane)
        self.assertIn("f\"Lab-PR: forge:{self.name}!{p['number']}\"", lane)

    def test_on_github_it_starts_as_before(self):
        self.assertEqual(self.begun(home="github", head={"sha": SHA2}), (1, ["started review"]))


if __name__ == "__main__":
    unittest.main()
