import unittest
from unittest import mock

import act
import fake_github as fx
from agentlib import effectivescope, keptverdict, markers, mergequeue, planner, reviewguard, unstick, verdict
from agentlib.github import ACTIONS_BOT

from test_kept_verdict import kept_zip


class PostedScope(unittest.TestCase):
    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.cfg = fx.cfg()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", fx.SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [])
        self.task = markers.task_hash("An issue", "")
        self.inputs = {"repo": "app", "issue": 7, "epoch": fx.EPOCH, "task_hash": self.task}
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.run_ledger(fx.started("app", 7, task=self.task))
        self.run = fx.review_run("app", 12, fx.SHA)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(act.runtime, "now", return_value=fx.NOW).start()
        # A tick at GitHub, as its Actions say: a kept verdict's line (`posted`) counts there
        # (agentlib/keptverdict.py `none_here`; on the forge, or anywhere that doesn't say, none does).
        mock.patch.dict("os.environ", {"GITHUB_SERVER_URL": "https://github.com", "AGENT_RUN_PLACE": ""}).start()

    def narrow(self, at=None, author=ACTIONS_BOT):
        at = at or fx.ago(hours=2)
        text = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 0, "d" * 32, fx.TICK_RUN,
                              {"why": "Keep exact lookup", "done_when": "Only exact paths match",
                               "task_card": "app#7", "task_hash": self.task, "task_at": at}, None)
        self.gh.state_issue("Unstick", 90, [fx.comment(text, user=author, at=at)])

    def result(self, outcome="approve", scope="", posted=False):
        row = fx.ledger("app", 7, fx.SHA, verdict=outcome, risk="low", run=self.run)
        field = (f" scope={scope}" if scope else "") + (f" posted={fx.TICK_RUN}" if posted else "")
        row["body"] = row["body"].replace(" -->", field + " -->", 1)
        self.gh.comment_map[(fx.CONTROL, 2)] = [row]

    def publish(self):
        scope = effectivescope.resolve(self.gh, self.cfg, self.inputs)
        text = effectivescope.publication_marker(self.inputs, scope, fx.SHA, fx.work_run("app", 7))
        self.gh.comment_map[(fx.CONTROL, 2)].append(fx.comment(text, user=ACTIONS_BOT))
        return scope.digest

    def plan(self):
        return planner.build_plan(self.cfg, self.gh, fx.NOW, 2, ())

    def kinds(self, plan):
        return [action["type"] for action in plan["actions"] if action.get("repo") == "app"]

    def execute(self, action):
        actor = act.Actor(self.cfg, self.gh, self.gh, "main")
        actor.merge(action)
        return actor

    def test_newer_narrowing_holds_old_posted_approval_and_rejection_without_writer(self):
        for outcome in ("approve", "request_changes"):
            with self.subTest(outcome=outcome):
                self.setUp()
                self.result(outcome, posted=True)
                self.narrow(at=fx.ago(minutes=10))
                plan = self.plan()
                self.assertEqual(self.kinds(plan), [])
                self.assertTrue(any(row["kind"] == "scope" for row in plan["waiting"]))

    def test_current_narrowing_rejects_unbound_and_wrong_scope_results(self):
        for scope in ("", "none", "b" * 64):
            for outcome in ("approve", "request_changes"):
                with self.subTest(scope=scope, outcome=outcome):
                    self.setUp()
                    self.narrow()
                    self.result(outcome, scope)
                    self.publish()
                    self.assertEqual(self.kinds(self.plan()), ["review"])

    def test_matching_scoped_approval_still_merges(self):
        self.narrow()
        digest = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        self.result(scope=digest, posted=True)
        self.publish()
        plan = self.plan()
        self.assertEqual(self.kinds(plan), ["merge"])
        self.execute(plan["actions"][0])
        self.assertEqual(len([row for row in self.gh.log if row[0] == "merge"]), 1)

    def later(self, move, minutes):
        """Another of VECTOR's moves on the ticket, `minutes` before now (its start label went on 60 before)."""
        at = fx.ago(minutes=minutes)
        text = unstick.comment(("app", 7), "blocked", move, False, "issue", 0, "e" * 32, fx.TICK_RUN,
                               {"why": "The change needs this file", "done_when": "Only exact paths match" if move == "narrow" else "",
                                "task_card": "app#7", "task_hash": self.task, "task_at": at}, None)
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(text, user=ACTIONS_BOT, at=at))

    def published(self, outcome="approve"):
        self.setUp()
        self.narrow()
        digest = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        self.result(outcome, scope=digest)
        self.publish()
        return digest

    def merged(self):
        return len([row for row in self.gh.log if row[0] == "merge"])

    def test_a_file_opened_after_the_publication_keeps_head_and_approval(self):
        """Seven pull requests on 25 Dec 2026: VECTOR opened the file their ready patch needed, and that held them for good."""
        digest = self.published()
        self.later("open", 10)
        self.assertNotEqual(effectivescope.resolve(self.gh, self.cfg, self.inputs).digest, digest)
        plan = self.plan()
        self.assertEqual(self.kinds(plan), ["merge"], plan["waiting"])
        self.execute(plan["actions"][0])
        self.assertEqual(self.merged(), 1)

    def test_a_file_opened_between_the_plan_and_the_merge_does_not_stop_it(self):
        for queue in (False, True):
            with self.subTest(queue=queue):
                self.published()
                action = self.plan()["actions"][0]
                self.later("open", 1)
                actor = self.execute({**action, "queue": queue})
                self.assertNotEqual(actor.results[-1][0], "merge skipped")

    def test_an_approval_of_another_commit_counts_for_none(self):
        """The head is another commit than the approved one, published before the file was opened too."""
        self.published()
        self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA2
        self.gh.checks[("app", fx.SHA2)] = [fx.check()]
        scope = effectivescope.resolve(self.gh, self.cfg, self.inputs)
        self.gh.comment_map[(fx.CONTROL, 2)].append(
            fx.comment(effectivescope.publication_marker(self.inputs, scope, fx.SHA2, fx.work_run("app", 7)), user=ACTIONS_BOT))
        self.later("open", 10)
        self.assertEqual(self.kinds(self.plan()), ["review"])

    def test_a_refusal_given_before_the_file_was_opened_still_stands(self):
        self.published("request_changes")
        self.later("open", 10)
        self.assertNotIn("merge", self.kinds(self.plan()))

    def test_a_refusal_after_the_file_was_opened_ends_the_approval_from_before_it(self):
        self.published()
        self.later("open", 10)
        action = self.plan()["actions"][0]
        now = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        row = fx.ledger("app", 7, fx.SHA, "request_changes", "low", run=self.run, at=markers.iso(fx.NOW))
        row["body"] = row["body"].replace(" -->", f" scope={now} -->", 1)
        self.gh.comment_map[(fx.CONTROL, 2)].append(row)
        self.assertNotIn("merge", self.kinds(self.plan()))
        self.assertEqual(self.execute(action).results[-1][0], "merge skipped")

    def test_a_new_narrowing_rule_or_drop_holds_head_and_approval_opened_file_or_not(self):
        """90 minutes ago is before the start label (the attempt began on the new decision), 5 is after it."""
        for move in ("narrow", "rule", "drop"):
            for minutes in (90, 5):
                with self.subTest(move=move, minutes=minutes):
                    self.published()
                    self.later("open", 100 if minutes == 90 else 10)
                    action = self.plan()["actions"][0]
                    self.assertEqual(action["type"], "merge")
                    self.later(move, minutes)
                    plan = self.plan()
                    self.assertNotIn("merge", self.kinds(plan))
                    self.assertTrue(any(row["kind"] == "scope" for row in plan["waiting"]), plan["waiting"])
                    self.assertEqual(self.execute(action).results[-1][0], "merge skipped")
                    self.assertEqual(self.merged(), 0)

    def test_a_new_narrowing_drops_the_approval_even_where_its_head_is_published_again(self):
        """The head holds for the new narrowing, the approval was given for the one before: reviewed again, never merged on it."""
        self.published()
        self.later("open", 100)
        action = self.plan()["actions"][0]
        self.later("narrow", 90)
        self.publish()
        self.assertEqual(self.kinds(self.plan()), ["review"])
        now = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        self.assertEqual(self.execute({**action, "scope_digest": now}).results[-1][0], "merge skipped")
        self.assertEqual(self.merged(), 0)

    def test_a_verdict_kept_before_a_file_was_opened_is_written_and_none_from_another_narrowing(self):
        """A review run finished its verdict and could not write it (agentlib/keptverdict.py); then VECTOR moved."""
        for move, written in (("open", True), ("narrow", False)):
            with self.subTest(move=move):
                self.setUp()
                self.narrow()
                scope = effectivescope.resolve(self.gh, self.cfg, self.inputs)
                run = fx.register(7_100_000 + len(fx.RUN_INFOS), "review.yml", f"review app#12 {fx.SHA}")
                self.gh.runs.append(dict(fx.RUN_INFOS[run], conclusion="failure"))
                artifact, raw, _comment = kept_zip(run, binding=keptverdict.Binding(self.task, fx.EPOCH, scope.digest))
                self.gh.artifacts[(run, keptverdict.ARTIFACT)] = (artifact, raw)
                if written:
                    self.publish()
                self.later(move, 90)      # before the start label, an hour ago
                if not written:           # the head is published for the new narrowing: only the verdict is of the old one
                    self.publish()
                plan = self.plan()
                self.assertEqual("kept_verdict" in self.kinds(plan), written, plan["waiting"])
                self.assertEqual("review" in self.kinds(plan), not written, "one from another narrowing is reviewed again")
                if written:
                    actor = act.Actor(self.cfg, self.gh, self.gh, "main")
                    with mock.patch.dict("os.environ", {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                        actor.run({"actions": [a for a in plan["actions"] if a["type"] == "kept_verdict"]})
                    self.assertEqual(actor.results[-1][0], "kept verdict written")

    def test_legacy_no_narrowing_and_forged_narrowing_keep_approval_behavior(self):
        for forged in (False, True):
            with self.subTest(forged=forged):
                self.setUp()
                self.result()
                if forged:
                    self.narrow(author="mallory")
                plan = self.plan()
                self.assertEqual(self.kinds(plan), ["merge"])
                self.execute(plan["actions"][0])
                self.assertEqual(len([row for row in self.gh.log if row[0] == "merge"]), 1)

    def test_narrowing_after_planning_blocks_merge_and_queue_admission(self):
        self.result()
        action = self.plan()["actions"][0]
        self.narrow(at=fx.ago(minutes=10))
        for queue in (False, True):
            with self.subTest(queue=queue):
                self.gh.log.clear()
                actor = self.execute({**action, "queue": queue})
                self.assertEqual(self.gh.log, [])
                self.assertEqual(actor.results[-1][0], "merge skipped")

    def test_current_scope_cannot_bless_missing_publication_or_changed_task(self):
        for change in ("publication", "task", "result", "head", "edited", "new_rejection", "wrong_run", "wrong_pr_run", "branch"):
            with self.subTest(change=change):
                self.setUp()
                self.narrow()
                digest = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
                self.result(scope=digest)
                self.publish()
                action = self.plan()["actions"][0]
                if change == "publication":
                    self.gh.comment_map[(fx.CONTROL, 2)].pop()
                elif change == "task":
                    self.gh.items["app"].append({**fx.issue(7), "body": "Changed task"})
                elif change == "head":
                    self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA2
                elif change == "edited":
                    self.gh.comment_map[(fx.CONTROL, 2)][0]["updated_at"] = markers.iso(fx.NOW)
                elif change == "new_rejection":
                    row = fx.ledger("app", 7, fx.SHA, "request_changes", "low", run=self.run, at=markers.iso(fx.NOW))
                    row["body"] = row["body"].replace(" -->", f" scope={digest} -->", 1)
                    self.gh.comment_map[(fx.CONTROL, 2)].append(row)
                elif change == "wrong_run":
                    self.gh.bad_runs[self.run] = {**fx.RUN_INFOS[self.run], "head_branch": "untrusted"}
                elif change == "wrong_pr_run":
                    self.gh.bad_runs[self.run] = {**fx.RUN_INFOS[self.run], "display_title": f"review app#13 {fx.SHA}"}
                elif change == "branch":
                    self.gh.pulls[("app", 12)]["head"]["ref"] = "agent/issue-8"
                else:
                    self.gh.comment_map[(fx.CONTROL, 2)][0]["body"] = self.gh.comment_map[(fx.CONTROL, 2)][0]["body"].replace(digest, "b" * 64)
                self.gh.log.clear()
                actor = self.execute(action)
                self.assertEqual(self.gh.log, [])
                self.assertEqual(actor.results[-1][0], "merge skipped")

    def test_auxiliary_rejection_counters_exclude_stale_history(self):
        self.narrow()
        self.result("request_changes")
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        instance.review_lines = markers.ledger_entries(self.gh.comment_map[(fx.CONTROL, 2)], ACTIONS_BOT)
        self.assertEqual(instance.rejections("app", 7, None), 0)
        self.assertEqual(instance.reviews_used("app", 7)[0], 0)
        self.assertEqual(len(instance.review_lines), 1)

    def test_scope_error_blocks_auxiliary_dispatch_even_if_rejections_are_zero(self):
        self.narrow(at=fx.ago(minutes=10))
        self.result("request_changes")
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        instance.review_lines = markers.ledger_entries(self.gh.comment_map[(fx.CONTROL, 2)], ACTIONS_BOT)
        self.assertEqual(instance.rejections("app", 7, None), 0)
        self.assertIsNone(instance.reviews_used("app", 7))
        for kind in ("work", "review", "merge"):
            instance.act(kind, "ordinary routing", repo="app", issue=7, pr=12)
        self.assertEqual(instance.actions, [])
        self.assertEqual([row["kind"] for row in instance.waiting], ["scope"] * 3)

    def test_relabel_does_not_replace_existing_work_epoch_to_bless_new_narrowing(self):
        self.result()
        self.narrow(at=fx.ago(minutes=10))
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(minutes=1))]
        plan = self.plan()
        self.assertEqual(self.kinds(plan), [])
        self.assertTrue(any(row["kind"] == "scope" for row in plan["waiting"]))

    def test_no_narrow_auxiliary_dispatch_remains_available(self):
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        instance.act("work", "ordinary first work", repo="app", issue=7)
        self.assertEqual([row["type"] for row in instance.actions], ["work"])

    def test_fresh_narrow_after_completed_attempt_can_start_without_retained_head(self):
        self.gh.items["app"].clear()
        self.gh.pulls.clear()
        self.gh.add_issue("app", 7, labeled_at=fx.ago(minutes=1))
        self.gh.items["app"][0].update(title="An issue", body="", comments=0)
        self.narrow(at=fx.ago(minutes=10))
        plan = self.plan()
        work = [action for action in plan["actions"] if action["type"] == "work"]
        self.assertEqual(len(work), 1, plan["waiting"])
        self.assertEqual(work[0]["epoch"], markers.epoch_of(markers.parse_time(fx.ago(minutes=1))))
        self.assertFalse(work[0].get("prior"))

    def test_separate_planner_instances_reread_changed_task(self):
        self.narrow()
        digest = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        self.result(scope=digest)
        self.publish()
        self.assertEqual(self.kinds(self.plan()), ["merge"])
        self.gh.items["app"].append({**fx.issue(7), "body": "Changed task"})
        self.assertEqual(self.kinds(self.plan()), [])

    def test_eligible_saved_archive_keeps_original_epoch_without_open_pr(self):
        self.gh.items["app"].clear()
        self.gh.pulls.clear()
        self.gh.add_issue("app", 7, labeled_at=fx.ago(minutes=7))
        self.gh.items["app"][0].update(title="An issue", body="", comments=0)
        run = fx.work_run("app", 7)
        text = markers.kept_marker("app", 7, 1, run, 9001, "e" * 64, fx.SHA, fx.TIP, "f" * 64, [run], True)
        self.gh.comment_map[(fx.CONTROL, 2)] = [fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=5))]
        self.narrow(at=fx.ago(minutes=10))
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        plan = instance.run()
        self.assertIsNotNone(instance.kept_for("app", 7, markers.parse_epoch(fx.EPOCH)))
        self.assertEqual(self.kinds(plan), [])
        with self.assertRaises(effectivescope.ScopeError):
            instance.verdict_scope("app", 7)

    def test_matching_scope_can_enqueue_through_ordinary_admission(self):
        self.narrow()
        digest = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        self.result(scope=digest)
        self.publish()
        action = self.plan()["actions"][0]
        self.execute({**action, "queue": True})
        self.assertEqual([row[0] for row in self.gh.log], ["comment", "add_labels"])
        queued, = mergequeue.records(self.gh.log[0][3])
        approval = reviewguard.Approval("app", queued["issue"], 12, queued["sha"], queued["work"],
                                       queued["task"], queued["epoch"], queued["scope"])
        reviewguard.check(self.gh, self.gh, self.cfg, approval)
        self.assertEqual((approval.task_hash, approval.epoch, approval.scope_digest), (self.task, fx.EPOCH, digest))

    def test_final_queue_guard_rejects_new_scope_after_admission(self):
        self.narrow()
        digest = effectivescope.resolve(self.gh, self.cfg, self.inputs).digest
        self.result(scope=digest)
        self.publish()
        action = self.plan()["actions"][0]
        self.execute({**action, "queue": True})
        queued, = mergequeue.records(self.gh.log[0][3])
        approval = reviewguard.Approval("app", queued["issue"], 12, queued["sha"], queued["work"],
                                       queued["task"], queued["epoch"], queued["scope"])
        self.gh.comment_map[(fx.CONTROL, 90)].clear()
        self.narrow(at=fx.ago(minutes=1))
        with self.assertRaises(effectivescope.ScopeError):
            reviewguard.check(self.gh, self.gh, self.cfg, approval)


class ScopeWire(unittest.TestCase):
    def test_malformed_queue_hints_raise_scope_error(self):
        fields = {"repo": "app", "issue": 7, "pr": 12, "head": fx.SHA, "run": 123}
        for key, value in (("scope_digest", None), ("scope_digest", "BAD"), ("epoch", []), ("task_hash", "x"),
                           ("run", True), ("issue", 0), ("head", "a" * 39)):
            with self.subTest(key=key, value=value), self.assertRaises(effectivescope.ScopeError):
                reviewguard.Approval(**{**fields, key: value})

    def test_trusted_renderer_round_trips_scope_in_same_comment(self):
        result = {**verdict.parse_verdict(fx.answer()), "error": ""}
        for scope in ("", "none", "a" * 64):
            with self.subTest(scope=scope):
                text = verdict.render_ledger_comment(result, "app", 7, fx.SHA, "gate", scope_digest=scope)
                entry, = markers.ledger_entries([fx.comment(text, user=ACTIONS_BOT)], ACTIONS_BOT)
                self.assertEqual(entry.scope_digest, scope)

    def test_scope_from_model_result_does_not_supply_trusted_binding(self):
        result = {**verdict.parse_verdict(fx.answer()), "error": ""}
        result["scope_digest"] = "a" * 64
        fields = markers.parse_review_marker(verdict.render_ledger_comment(result, "app", 7, fx.SHA, "gate"))
        self.assertNotIn("scope", fields)

    def test_invalid_or_duplicate_scope_marker_is_not_an_approval(self):
        text = markers.review_marker("approve", "low", fx.SHA, repo="app", issue=7)
        for field in ("scope=bogus", "scope=" + "A" * 64, "scope=none scope=" + "b" * 64):
            with self.subTest(field=field):
                row = fx.comment(text.replace(" -->", " " + field + " -->"), user=ACTIONS_BOT)
                self.assertEqual(markers.ledger_entries([row], ACTIONS_BOT), [])
