"""The merge path of an item's pull request (docs/plane.md, "Starting from
the item", P4b 3c-5): behind `tickets.plane.direct_merge` (off by default;
only with `direct`), a pull request from `agent/<REF>` merges when green and
approved with low risk by its subject, by the gates an issue's pull request
merges by; Act checks it again by its subject before it merges
(reviewguard `check_subject`), and the merged line names the subject.

Run: python3 -m unittest discover -s tests -p test_plane_item_merge.py
"""

from __future__ import annotations

import dataclasses
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_actor import ActorFixture
from fake_github import ACTIONS_BOT, FakeGitHub

import act
from agentlib import config, effectivescope, forgestarts, markers, mergequeue, reviewguard

import test_plane
from test_plane import document, item
from test_plane_direct import DIRECT, direct_cfg, with_route
from test_plane_item_followback import BRANCH, SUBJECT, the_task

MERGE = DIRECT.replace("    direct: true\n", "    direct: true\n    direct_merge: true\n")


def merge_cfg(text: str = MERGE):
    return config.parse(fx.BUSINESS + text)


class Config(unittest.TestCase):
    def test_off_unless_on_a_boolean_and_only_with_direct(self):
        self.assertFalse(direct_cfg().plane.direct_merge)
        self.assertTrue(merge_cfg().plane.direct_merge)
        for bad in (MERGE.replace("direct_merge: true", "direct_merge: yes please"), MERGE.replace("    direct: true\n", "")):
            with self.assertRaises(config.ConfigError):
                merge_cfg(bad)


def verdict_line(verdict="approve", risk="low", sha=fx.SHA, run=None, subject=SUBJECT, base=fx.TIP, at=None):
    run = fx.review_run("app", 13, sha) if run is None else run
    body = markers.review_marker(verdict, risk, sha, repo="app", issue=0, base=base, run=run, subject=subject)
    return fx.comment(body + f"\napp {subject}\n- Looks right.", user=ACTIONS_BOT, at=at or fx.ago(minutes=5))


class Planner(test_plane.Base):
    def setUp(self):
        super().setUp()
        _title, _body, self.task = the_task()
        epoch = markers.epoch_of(markers.parse_time(item()["ready_by"]["at"]))
        self.start = markers.run_marker("start", "app", 0, epoch, "new", 1, self.task.fingerprint, run=fx.TICK_RUN,
                                        ghost={"id": "builder_max", "assigned_by": "rotation"}, subject=SUBJECT)
        self.gh.add_pull("app", 13, 0, ref=BRANCH)
        self.gh.checks[("app", fx.SHA)] = [fx.check()]

    def plan(self, *verdicts, cfg_=None, start=None, doc=None, forge=None):
        self.gh.run_ledger(fx.comment(start or self.start, user=ACTIONS_BOT, at=fx.ago(minutes=30)))
        self.gh.state_issue("Reviews", 4, list(verdicts))
        doc = doc or with_route(document(item(state={"name": "In Progress", "group": "started"})))
        return super().plan(doc=doc, cfg_=cfg_ or merge_cfg(), forge=forge)

    def kinds(self, p):
        return [a["type"] for a in p["actions"] if a["type"] in ("merge", "review", "work", "stuck")]

    def why(self, p):
        return " ".join(w["why"] for w in p["waiting"] if w.get("number") == 13)

    def test_green_and_approved_by_its_subject_it_merges(self):
        p = self.plan(verdict_line())
        (merge,) = [a for a in p["actions"] if a["type"] == "merge"]
        self.assertEqual((merge["repo"], merge["pr"], merge["issue"], merge["subject"], merge["sha"], merge["branch"], merge["queue"]),
                         ("app", 13, 0, SUBJECT, fx.SHA, BRANCH, False))
        self.assertEqual((merge["task_hash"], merge["scope_digest"], merge["approved_run"]), (self.task.fingerprint, "none", fx.review_run("app", 13, fx.SHA)))
        self.assertEqual(self.kinds(p), ["merge"], "no review, no work, no copy")

    def test_off_the_switch_a_person_merges(self):
        p = self.plan(verdict_line(), cfg_=direct_cfg())
        self.assertEqual(self.kinds(p), [])
        self.assertIn("a person merges it", self.why(p))

    def test_no_verdict_yet_it_is_reviewed_by_its_subject(self):
        (review,) = [a for a in self.plan()["actions"] if a["type"] == "review"]
        self.assertEqual((review["subject"], review["pr"], review["task_hash"]), (SUBJECT, 13, self.task.fingerprint))

    def test_a_verdict_from_a_run_that_does_not_check_out_does_not_count(self):
        p = self.plan(verdict_line(run=fx.work_run("app", 7)))
        self.assertEqual(self.kinds(p), ["review"], "an issue's work run cannot vouch for an item's head")

    def test_another_subjects_verdict_does_not_count(self):
        self.assertEqual(self.kinds(self.plan(verdict_line(subject="plane:ACME-8"))), ["review"])

    def fix_of(self, p):
        (work,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual((work["issue"], work["subject"], work["mode"], work["pr"], work["label_number"]), (0, SUBJECT, "fix", 13, 0))
        self.assertEqual(work["task_hash"], self.task.fingerprint)
        self.assertEqual([a["type"] for a in p["actions"] if a["type"] in ("merge", "review")], [])
        return work

    def test_red_checks_start_a_fix_round_by_its_subject(self):
        self.gh.checks[("app", fx.SHA)] = [fx.check(conclusion="failure")]
        work = self.fix_of(self.plan(verdict_line()))
        self.assertEqual(work["reason"], "checks")
        self.assertIn("failing checks", work["why"])

    def test_pending_checks_wait(self):
        self.gh.checks[("app", fx.SHA)] = [fx.check(status="in_progress", conclusion=None)]
        self.assertEqual(self.kinds(self.plan(verdict_line())), [])

    def test_its_run_on_the_labs_forge_says_where_it_is(self):
        settings = dataclasses.replace(merge_cfg(), forge_runs={"app": ("work", "review")})
        for since, said in ((None, forgestarts.THERE), (fx.ago(minutes=15), forgestarts.NO_PLACE)):
            run = {"start": "st-" + "3" * 32, "kind": "work", "name": f"work app#0 {SUBJECT} fix a2", "state": "open", "created_at": fx.ago(minutes=20), "over_at": None,
                   "waiting_since": since}
            place = forgestarts.Place(settings, {"chains": [run], "files": {"work": True, "review": True}})
            p = self.plan(verdict_line(), cfg_=settings, forge=place)
            self.assertIn(f"{SUBJECT}: a run of the item is at work" + said, self.why(p))

    def test_a_conflict_starts_a_fix_round(self):
        self.gh.pulls[("app", 13)]["mergeable"] = False
        self.assertEqual(self.fix_of(self.plan(verdict_line()))["reason"], "conflict")

    def test_changes_asked_start_a_fix_round(self):
        work = self.fix_of(self.plan(verdict_line("request_changes", "medium")))
        self.assertEqual(work["reason"], "review")
        self.assertIn("the reviewer asked for changes", work["why"])

    def fix_line(self, n):
        line = markers.run_marker("start", "app", 0, self.epoch(), "fix", 1, self.task.fingerprint, run=fx.TICK_RUN, subject=SUBJECT)
        return fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=20 - n), id=100 + n)

    def epoch(self):
        return markers.epoch_of(markers.parse_time(item()["ready_by"]["at"]))

    def plan_with(self, *lines):
        self.gh.run_ledger(fx.comment(self.start, user=ACTIONS_BOT, at=fx.ago(minutes=30)), *lines)
        self.gh.state_issue("Reviews", 4, [verdict_line()])
        return test_plane.Base.plan(self, doc=with_route(document(item(state={"name": "In Progress", "group": "started"}))), cfg_=merge_cfg())

    def test_the_fix_rounds_used_up_one_clean_restart_then_a_person(self):
        """P4b 3c-9: as an issue's pull request (`fix_or_stuck`): once its fix
        rounds are used up, one clean restart of the item, by its subject; after
        that restart's own fix rounds, a person."""
        self.gh.checks[("app", fx.SHA)] = [fx.check(conclusion="failure")]
        cfg = merge_cfg()
        rounds = cfg.limit("max_fix_attempts")
        self.assertLess(rounds + 1, cfg.start_cap, "the restart fits under the start cap")
        fixes = [self.fix_line(n) for n in range(rounds)]
        (work,) = [a for a in self.plan_with(*fixes)["actions"] if a["type"] == "work"]
        self.assertEqual((work["issue"], work["subject"], work["mode"], work["ledger_mode"], work["reason"]), (0, SUBJECT, "new", "restart", "restart"))
        self.assertEqual(work["restart"], {"pr": 13, "branch": BRANCH})
        self.assertEqual((work["attempt"], work["task_hash"], work["epoch"]), (rounds + 2, self.task.fingerprint, self.epoch()))
        self.assertIn("one clean restart", work["why"])
        restart = fx.comment(markers.run_marker("start", "app", 0, self.epoch(), "restart", 1, self.task.fingerprint, run=fx.TICK_RUN, subject=SUBJECT),
                             user=ACTIONS_BOT, at=fx.ago(minutes=15), id=150)
        p = self.plan_with(*fixes, restart)
        self.assertEqual(self.kinds(p), [])
        self.assertIn("a person moves it on", self.why(p), "the restart was the last start the caps allow")
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [], "never a second restart")

    def test_another_items_fix_rounds_are_not_this_ones(self):
        self.gh.checks[("app", fx.SHA)] = [fx.check(conclusion="failure")]
        other = [fx.comment(markers.run_marker("start", "app", 0, self.epoch(), "fix", 1, "a" * 32, run=fx.TICK_RUN, subject="plane:ACME-8"),
                            user=ACTIONS_BOT, at=fx.ago(minutes=20 - n), id=200 + n) for n in range(merge_cfg().limit("max_fix_attempts"))]
        self.fix_of(self.plan_with(*other))

    def test_turned_down_too_often_waits_for_a_person(self):
        most = merge_cfg().limit("max_review_rounds")
        turned = [verdict_line("request_changes", "medium", sha=f"{n:040x}", run=fx.review_run("app", 13, f"{n:040x}"), at=fx.ago(minutes=25 - n))
                  for n in range(1, most)]
        p = self.plan(*turned, verdict_line("request_changes", "medium"))
        self.assertEqual(self.kinds(p), [])
        self.assertIn("turned it down", self.why(p))

    def test_an_item_edited_since_its_start_waits(self):
        edited = self.start.replace(self.task.fingerprint, "0" * 32)
        p = self.plan(verdict_line(), start=edited)
        self.assertEqual(self.kinds(p), [])
        self.assertIn("edited in Plane", self.why(p))

    def test_an_item_no_longer_listed_waits(self):
        p = self.plan(verdict_line(), doc=with_route(document()))
        self.assertEqual(self.kinds(p), [])
        self.assertIn("not listed", self.why(p))

    def test_stuck_and_draft_wait(self):
        self.gh.items["app"][-1]["labels"].append({"name": "agent-stuck"})
        self.assertEqual(self.kinds(self.plan(verdict_line())), [])
        self.gh.items["app"][-1]["labels"].pop()
        self.gh.pulls[("app", 13)]["draft"] = True
        self.assertEqual(self.kinds(self.plan(verdict_line())), [])

    def test_a_moved_base_is_reviewed_again(self):
        p = self.plan(verdict_line(base="b" * 40))
        self.assertEqual(self.kinds(p), ["review"])

    def test_a_gated_label_waits_for_a_person(self):
        self.gh.pulls[("app", 13)]["labels"].append({"name": "agent-gated-path"})
        self.gh.items["app"][-1]["labels"].append({"name": "agent-gated-path"})
        p = self.plan(verdict_line())
        self.assertEqual(self.kinds(p), [])


def queued(on=True):
    """`app` is (or is not) a repository the merge queue serves."""
    from agentlib import planner
    return mock.patch.object(planner._Planner, "merge_queue", lambda self, name: on and name == "app")


class Queue(Planner):
    """P4b 3c-8: where the merge queue serves the repository, an item's merge is a queueing, as an issue's."""

    def test_the_merge_is_a_queueing(self):
        with queued():
            (merge,) = [a for a in self.plan(verdict_line())["actions"] if a["type"] == "merge"]
        self.assertEqual((merge["subject"], merge["issue"], merge["queue"]), (SUBJECT, 0, True))

    def test_queued_it_is_merging(self):
        self.gh.items["app"][-1]["labels"].append({"name": mergequeue.LABEL})
        with queued():
            p = self.plan(verdict_line())
        self.assertEqual(self.kinds(p), [])
        self.assertIn("in the merge queue", self.why(p))

    def dequeued(self, reason):
        enqueue = fx.comment(mergequeue.enqueue_comment(fx.SHA, 0, 13, "t (#13)", "m", subject=SUBJECT), at=fx.ago(minutes=10), id=1)
        out = fx.comment(mergequeue.record("dequeued", sha=fx.SHA, reason=reason), user=fx.OWNER, at=fx.ago(minutes=5), id=2)
        self.gh.comment_map[("app", 13)] = [enqueue, out]
        with queued():
            return self.plan(verdict_line())

    def test_taken_out_red_or_conflicting_it_gets_a_fix_round(self):
        for reason, kind in (("checks failed on its queue commit: build=FAILURE", "checks"), ("it conflicts with the entries ahead", "conflict")):
            with self.subTest(reason=reason):
                (work,) = [a for a in self.dequeued(reason)["actions"] if a["type"] == "work"]
                self.assertEqual((work["subject"], work["mode"], work["reason"], work["pr"]), (SUBJECT, "fix", kind, 13))

    def test_the_queues_own_refusals_wait_for_a_person(self):
        p = self.dequeued(mergequeue.PERSON_REASONS[1] + ", which a person merges")
        self.assertEqual(self.kinds(p), [])
        self.assertIn("a person merges", self.why(p))


class Acts(unittest.TestCase):
    def setUp(self):
        # The approval counts for a while after NOW; by the machine's own clock these failed from some day on.
        clock = mock.patch("agentlib.runtime.now", lambda: fx.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = fx.cfg()
        self.gh.add_pull("app", 13, 0, ref=BRANCH)
        self.run = fx.review_run("app", 13, fx.SHA)
        self.gh.state_issue("Reviews", 4, [verdict_line()])
        self.gh.run_ledger()

    def action(self, **over):
        action = {"type": "merge", "repo": "app", "pr": 13, "issue": 0, "subject": SUBJECT, "sha": fx.SHA, "method": "squash", "branch": BRANCH,
                  "title": "Fix the parser", "approved_run": self.run, "task_hash": "a" * 32, "epoch": fx.EPOCH, "scope_digest": "none",
                  "queue": False, "why": "green"}
        action.update(over)
        return action

    def execute(self, action):
        actor = act.Actor(self.cfg, self.gh, self.gh, "main")
        actor.run({"actions": [action]})
        return actor

    def test_it_merges_by_its_subject_and_the_merged_line_names_it(self):
        self.execute(self.action())
        ((_, repo, number, sha, method, title, message),) = self.gh.did("merge")
        self.assertEqual((repo, number, sha, title), ("app", 13, fx.SHA, "Fix the parser (#13)"))
        self.assertIn("Plane ACME-7", message)
        self.assertNotIn("Issue #", message)
        written = [fx.comment(row[3], user=ACTIONS_BOT) for row in self.gh.log if row[0] == "comment" and "kind=merged" in row[3]]
        lines = markers.merged_entries(written, ACTIONS_BOT)
        self.assertEqual([(m["issue"], m["subject"], m["pr"]) for m in lines], [(0, SUBJECT, 13)])

    def test_queued_by_its_subject(self):
        self.execute(self.action(queue=True))
        self.assertEqual(self.gh.did("merge"), [], "the queue merges it")
        ((_, _repo, number, body),) = [c for c in self.gh.log if c[0] == "comment"]
        (record,) = mergequeue.records(body)
        self.assertEqual((number, record["issue"], record["subject"], record["task"], record["scope"]), (13, 0, SUBJECT, "a" * 32, "none"))
        self.assertIn("Plane ACME-7.", record["message"])
        self.assertIn(("add_labels", "app", 13, (mergequeue.LABEL,)), self.gh.log)

    def test_anything_out_of_shape_is_not_merged(self):
        for over in ({"issue": 7}, {"subject": "ACME-7"}, {"subject": ""}, {"approved_run": 99},
                     {"scope_digest": "a" * 64}, {"task_hash": ""}, {"subject": "plane:ACME-8"}):
            with self.subTest(over=over):
                self.gh.log.clear()
                self.execute(self.action(**over))
                self.assertEqual(self.gh.did("merge"), [], over)

    def test_a_branch_that_is_not_the_subjects_is_not_merged(self):
        self.gh.pulls[("app", 13)]["head"]["ref"] = "agent/ACME-8"
        self.execute(self.action())
        self.assertEqual(self.gh.did("merge"), [])

    def test_check_subject_wants_the_latest_verdict_to_be_the_approval(self):
        approval = reviewguard.Approval("app", 0, 13, fx.SHA, self.run, "a" * 32, fx.EPOCH, "none", subject=SUBJECT)
        reviewguard.check_subject(self.gh, self.gh, self.cfg, approval)
        self.gh.comment_map[(fx.CONTROL, 4)].append(verdict_line("request_changes", "medium", at=fx.ago(minutes=1)))
        with self.assertRaises(effectivescope.ScopeError):
            reviewguard.check_subject(self.gh, self.gh, self.cfg, approval)

    def test_an_approval_edited_to_drop_its_scope_does_not_merge(self):
        # Astra on control#4508: an edited line with no scope read as one from before scopes.
        approval = reviewguard.Approval("app", 0, 13, fx.SHA, self.run, "a" * 32, fx.EPOCH, "none", subject=SUBJECT)
        scoped = markers.review_marker("approve", "low", fx.SHA, repo="app", issue=0, base=fx.TIP, run=self.run, subject=SUBJECT, scope_digest="none")
        line = fx.comment(scoped + f"\napp {SUBJECT}\n- Looks right.", user=ACTIONS_BOT, at=fx.ago(minutes=5))
        self.gh.comment_map[(fx.CONTROL, 4)] = [line]
        reviewguard.check_subject(self.gh, self.gh, self.cfg, approval)
        dropped = dict(line, body=line["body"].replace(" scope=none", ""), updated_at=fx.ago(minutes=1))
        self.assertNotIn("scope=", dropped["body"])
        self.gh.comment_map[(fx.CONTROL, 4)] = [dropped]
        with self.assertRaises(effectivescope.ScopeError):
            reviewguard.check_subject(self.gh, self.gh, self.cfg, approval)
        # Unedited, a line from before scopes still counts (the fixture's own, `verdict_line`).
        self.gh.comment_map[(fx.CONTROL, 4)] = [dict(dropped, updated_at=line["created_at"])]
        reviewguard.check_subject(self.gh, self.gh, self.cfg, approval)

    def test_an_issue_approval_is_as_before(self):
        with self.assertRaises(effectivescope.ScopeError):
            reviewguard.Approval("app", 0, 13, fx.SHA, self.run)
        with self.assertRaises(effectivescope.ScopeError):
            reviewguard.Approval("app", 7, 13, fx.SHA, self.run, subject=SUBJECT)
        self.assertEqual(reviewguard.Approval("app", 7, 13, fx.SHA, self.run).subject, "")


class FixStarts(ActorFixture, unittest.TestCase):
    """Act starts an item's fix round (planner `item_fix`) by its subject; never a restart or kept work."""

    def action(self, **over):
        return self.work_action(**{"issue": 0, "label_number": 0, "subject": SUBJECT, "attempt": 2, "mode": "fix", "pr": 13, "reason": "checks", **over})

    def test_a_fix_round_by_its_subject(self):
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.write.log, [], "no issue or pull request is labelled")
        ((_, workflow, _ref, inputs),) = self.control.did("dispatch")
        self.assertEqual((workflow, inputs["issue"], inputs["subject"], inputs["mode"], inputs["pr"]), ("work.yml", "0", SUBJECT, "fix", "13"))
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}} for e in self.control.did("comment")]
        (line,) = markers.run_entries(comments, ACTIONS_BOT)
        self.assertEqual((line["kind"], line["mode"], line["issue"], line.get("subject")), ("start", "fix", 0, SUBJECT))
        self.assertEqual(self.actor.failed, 0)

    def test_a_clean_restart_closes_the_items_pull_request_and_starts_it_again(self):
        action = self.action(mode="new", ledger_mode="restart", reason="restart", attempt=4, restart={"pr": 13, "branch": BRANCH})
        action.pop("pr")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            self.actor.run({"actions": [action]})
        comments = [e for e in self.write.log if e[0] == "comment"]
        self.assertEqual([(e[2], "the Plane item ACME-7 again" in e[3]) for e in comments], [(13, True)])
        self.assertIn(("close_pull", "app", 13), [e[:3] for e in self.write.log])
        self.assertNotIn("delete_branch", [e[0] for e in self.write.log], "its branch is kept")
        ((_, workflow, _ref, inputs),) = self.control.did("dispatch")
        self.assertEqual((workflow, inputs["issue"], inputs["subject"], inputs["mode"], inputs["reason"]), ("work.yml", "0", SUBJECT, "new", "restart"))
        written = [{"body": e[3], "user": {"login": ACTIONS_BOT}} for e in self.control.did("comment")]
        (line,) = markers.run_entries(written, ACTIONS_BOT)
        self.assertEqual((line["kind"], line["mode"], line.get("subject")), ("start", "restart", SUBJECT))

    def test_only_a_plain_fix_round(self):
        for over in ({"reason": ""}, {"reason": "restart"}, {"pr": 0}, {"restart": {"pr": 13, "branch": BRANCH}},
                     {"resume": {"prior": "1.2.3.4.5.none"}, "reason": "resume"}):
            self.setUp()
            with self.subTest(over=over), mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                self.actor.run({"actions": [self.action(**over)]})
                self.assertEqual(self.control.did("dispatch"), [])
                self.assertEqual(self.actor.failed, 1)


class MergedLine(unittest.TestCase):
    def test_an_items_pull_request_the_queue_merged_gets_its_line_by_subject(self):
        from agentlib import planner
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.run_ledger(fx.comment(markers.run_marker("start", "app", 0, fx.EPOCH, "new", 1, "a" * 32, run=fx.TICK_RUN, subject=SUBJECT), user=ACTIONS_BOT,
                                 at=fx.ago(days=1)),
                      fx.comment(markers.merged_marker("app", 3, 30, fx.SHA2, fx.TICK_RUN, "tick"), user=ACTIONS_BOT, at=fx.ago(days=1)))
        merged = dict(fx.pull(13, 0, ref=BRANCH), state="closed", merged_at=fx.ago(hours=3), merge_commit_sha=fx.SHA2,
                      labels=[{"name": "agent"}, {"name": mergequeue.LABEL}])
        gh.closed_pull_map = {"app": [merged]}
        gh.comment_map[("app", 13)] = [fx.comment(mergequeue.enqueue_comment(fx.SHA, 0, 13, "t (#13)", "m", 4242, subject=SUBJECT))]
        (line,) = [a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2)["actions"] if a["type"] == "merged_line"]
        self.assertEqual((line["pr"], line["issue"], line["subject"], line["by"], line["work"]), (13, 0, SUBJECT, "tick", 4242))
        control = FakeGitHub()
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            act.Actor(fx.cfg(), FakeGitHub(), control, "main").run({"actions": [line]})
        (entry,) = markers.merged_entries([fx.comment(c[3], user=ACTIONS_BOT) for c in control.did("comment")], ACTIONS_BOT)
        self.assertEqual((entry["pr"], entry["issue"], entry["subject"], entry["by"]), (13, 0, SUBJECT, "tick"))
        with self.assertRaises(ValueError):
            mergequeue.enqueue_comment(fx.SHA, 7, 13, "t", "m", subject=SUBJECT)

    def test_an_issues_merged_line_is_unchanged(self):
        line = markers.merged_marker("app", 7, 12, fx.SHA, 5, "tick", 9)
        self.assertEqual(line, f"<!-- agent-run kind=merged repo=app issue=7 epoch=0 pr=12 sha={fx.SHA} run=5 by=tick work=9 -->")
        (entry,) = markers.merged_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(entry["subject"], "")
        with self.assertRaises(ValueError):
            markers.merged_marker("app", 7, 12, fx.SHA, 5, "tick", subject=SUBJECT)


# The base classes' own tests run where they are defined.
for _name in dir(test_plane.Base):
    if _name.startswith("test_") and _name not in vars(Planner):
        setattr(Planner, _name, None)
for _name in dir(Planner):
    if _name.startswith("test_") and _name not in vars(Queue):
        setattr(Queue, _name, None)
del _name


if __name__ == "__main__":
    unittest.main()
