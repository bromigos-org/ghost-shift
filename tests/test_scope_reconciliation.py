"""Existing-head transitions preserve provenance and spend reviews, never writers."""
import copy
import unittest
from unittest import mock

import act
import fake_github as fx
import test_posted_verdict_scope as posted
from agentlib import effectivescope, planner, reviewguard, scopeanchor, scopereconcile, unstick
from agentlib.github import ACTIONS_BOT, GitHubError


class Reconciliation(unittest.TestCase):
    def setUp(self):
        self.case = posted.PostedScope()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.gh, self.cfg = self.case.gh, self.case.cfg
        self.gh.branch_pulls[("app", "agent/issue-7")] = [self.gh.pulls[("app", 12)]]
        self.case.narrow()
        self.old = effectivescope.resolve(self.gh, self.cfg, self.case.inputs).digest
        self.case.result(scope=self.old)
        self.case.publish()
        self.target = scopeanchor.Target("app", 7, 12, fx.SHA, self.case.task, fx.EPOCH)
        self.fields = {"why": "The saved code already covers the exact parser behavior", "done_when": "Only exact paths match", "title": "",
                       "task_card": "app#7", "task_hash": self.case.task, "task_at": fx.ago(minutes=5)}
        self.anchor = scopeanchor.discover(self.gh, self.cfg, self.target)
        self.receipt = scopereconcile.make(self.gh, self.cfg, self.target, self.anchor, "app#7", "e" * 32, self.fields)
        self.fields["reconcile"] = self.receipt.document()
        self.action = {"repo": "app", "issue": 7, "pr": 12, "where": "issue", "klass": "blocked", "move": "narrow", "reset": False,
                       "fields": self.fields, "request_id": "e" * 32, "line": "Review existing code under narrower acceptance.", "labels": []}
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(act.runtime, "run_id", return_value=fx.TICK_RUN).start()

    def append(self):
        body = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 12, "e" * 32, fx.TICK_RUN, self.fields, None)
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=1)))

    def plan(self):
        return self.case.plan()

    def kinds(self):
        return self.case.kinds(self.plan())

    def test_new_scope_reviews_same_head_and_never_reuses_old_approval(self):
        self.append()
        plan = self.plan()
        self.assertEqual(self.case.kinds(plan), ["review"], plan["waiting"])
        action, = plan["actions"]
        self.assertEqual((action["pr"], action["sha"], action["task_hash"], action["epoch"]), (12, fx.SHA, self.case.task, fx.EPOCH))
        with self.assertRaises(effectivescope.ScopeError):
            effectivescope.resolve(self.gh, self.cfg, self.case.inputs)
        self.assertEqual(effectivescope.resolve_review(self.gh, self.cfg, self.case.inputs, fx.SHA).digest, self.receipt.id)

    def test_fresh_rejection_holds_and_fresh_approval_uses_ordinary_merge(self):
        self.append()
        publication = self.gh.comment_map[(fx.CONTROL, 2)][-1]
        self.case.result("request_changes", self.receipt.id)
        self.gh.comment_map[(fx.CONTROL, 2)].append(publication)
        self.assertEqual(self.kinds(), [])
        self.case.result("approve", self.receipt.id)
        self.gh.comment_map[(fx.CONTROL, 2)].append(publication)
        plan = self.plan()
        self.assertEqual(self.case.kinds(plan), ["merge"], plan["waiting"])
        self.case.execute(plan["actions"][0])
        self.assertEqual([row[0] for row in self.gh.log], ["merge", "comment", "delete_branch"])

    def test_moved_head_task_and_changed_then_reverted_task_hold(self):
        for change in ("head", "task", "body_history", "title_history", "permission_history", "publication", "request"):
            with self.subTest(change=change):
                self.setUp()
                self.append()
                if change == "head":
                    self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA2
                elif change == "task":
                    self.gh.items["app"].append({**fx.issue(7), "body": "different task"})
                elif change == "body_history":
                    self.gh.edits[("app", 7)] = [{"at": fx.ago(minutes=20), "editor": fx.OWNER}]
                elif change == "title_history":
                    self.gh.events[("app", 7)].append({"event": "renamed", "created_at": fx.ago(minutes=20)})
                elif change == "permission_history":
                    self.gh.comment_map[("app", 7)] = [dict(fx.comment("agent-may-edit: x.py", user=fx.OWNER), updated_at=fx.ago(minutes=10))]
                elif change == "publication":
                    self.gh.comment_map[(fx.CONTROL, 2)].pop()
                else:
                    self.gh.comment_map[(fx.CONTROL, 90)][-1]["body"] = self.gh.comment_map[(fx.CONTROL, 90)][-1]["body"].replace("request=" + "e" * 32, "request=" + "f" * 32)
                self.assertEqual(self.kinds(), [])

    def test_duplicate_delivery_and_response_loss_have_one_authority_no_ready_label(self):
        writes = []
        def persist(owner, repo, number, body):
            writes.append((repo, number))
            if repo == fx.CONTROL:
                self.gh.comment_map[(repo, number)].append(fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=1)))
                raise GitHubError(503, "POST", "/comments", "response lost")
            raise GitHubError(503, "POST", "/comments", "display unavailable")
        with mock.patch.object(self.gh, "comment", side_effect=persist):
            actor = act.Actor(self.cfg, self.gh, self.gh, "main")
            actor.unstick(self.action)
            actor.unstick(self.action)
        self.assertEqual(writes, [(fx.CONTROL, 90), ("app", 12)])
        self.assertEqual(len(self.gh.comment_map[(fx.CONTROL, 90)]), 2)
        self.assertEqual(self.kinds(), ["review"])
        self.assertEqual(self.gh.log, [])

    def test_conflicting_duplicate_or_later_decision_holds(self):
        for conflict in (True, False):
            with self.subTest(conflict=conflict):
                self.setUp()
                self.append()
                latest = copy.deepcopy(self.gh.comment_map[(fx.CONTROL, 90)][-1])
                latest["created_at"] = fx.ago(seconds=10)
                if conflict:
                    latest["body"] = latest["body"].replace("Only exact paths match", "Something entirely different")
                else:
                    latest["body"] = unstick.comment(("app", 7), "blocked", "drop", False, "issue", 0, "f" * 32, fx.TICK_RUN,
                                                     {"why": "Stop this work", "done_when": "", "title": ""}, None)
                self.gh.comment_map[(fx.CONTROL, 90)].append(latest)
                self.assertEqual(self.kinds(), [])

    def test_copied_receipt_cannot_repair_a_conflicting_first_parent_or_request(self):
        for defect in ("request", "pr"):
            with self.subTest(defect=defect):
                self.setUp()
                self.append()
                first = self.gh.comment_map[(fx.CONTROL, 90)][-1]
                later = copy.deepcopy(first)
                later["created_at"] = fx.ago(seconds=10)
                old, new = (("request=" + "e" * 32, "request=" + "f" * 32) if defect == "request" else ("pr=12", "pr=13"))
                first["body"] = first["body"].replace(old, new, 1)
                self.gh.comment_map[(fx.CONTROL, 90)].append(later)
                self.assertEqual(self.kinds(), [])

    def test_stopped_display_does_not_block_review_but_still_blocks_merge(self):
        self.append()
        self.gh.items["app"][0]["labels"].append({"name": "agent-stuck"})
        self.assertEqual(self.kinds(), ["review"])
        publication = self.gh.comment_map[(fx.CONTROL, 2)][-1]
        self.case.result(scope=self.receipt.id)
        self.gh.comment_map[(fx.CONTROL, 2)].append(publication)
        self.assertEqual(self.kinds(), [])

    def test_resolved_historical_block_does_not_prevent_ordinary_merge(self):
        self.append()
        self.gh.events[("app", 7)].insert(0, fx.labeled("agent-blocked", at=fx.ago(days=2)))
        publication = self.gh.comment_map[(fx.CONTROL, 2)][-1]
        self.case.result(scope=self.receipt.id)
        self.gh.comment_map[(fx.CONTROL, 2)].append(publication)
        self.assertEqual(self.kinds(), ["merge"])

    def test_reconciliation_cannot_authorize_auxiliary_writer(self):
        self.append()
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        instance.run()
        instance.actions.clear()
        instance.act("work", "retry existing head", repo="app", issue=7)
        self.assertEqual(instance.actions, [])

    def test_model_cannot_supply_reconciliation_member(self):
        import json
        from agentlib import groom
        parsed, _ = unstick.parse_body("narrow", json.dumps(self.fields), groom.done_shape)
        self.assertIsNone(parsed)

    def test_producer_revalidates_before_write_and_reports_a_hold(self):
        for change in ("head", "task", "new_decision", "stale_snapshot"):
            with self.subTest(change=change):
                self.setUp()
                if change == "head":
                    self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA2
                elif change == "task":
                    self.gh.items["app"].append({**fx.issue(7), "body": "replacement task"})
                elif change == "new_decision":
                    body = unstick.comment(("app", 7), "blocked", "drop", False, "issue", 0, "f" * 32, fx.TICK_RUN,
                                           {"why": "Stop the old change", "done_when": "", "title": ""}, None)
                    self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=1)))
                else:
                    self.action["fields"] = dict(self.fields, task_at=fx.ago(days=2))
                actor = act.Actor(self.cfg, self.gh, self.gh, "main")
                actor.unstick(self.action)
                self.assertEqual(self.gh.log, [])
                self.assertEqual(actor.results[-1][0], "review scope held")

    def test_final_guard_rejects_receipt_borrowed_for_another_pull(self):
        self.append()
        self.gh.add_pull("app", 13, 7)
        approval = reviewguard.Approval("app", 7, 13, fx.SHA, self.case.run, self.target.task_hash, fx.EPOCH, self.receipt.id)
        with self.assertRaisesRegex(effectivescope.ScopeError, "different pull request"):
            reviewguard.check(self.gh, self.gh, self.cfg, approval)
        self.assertEqual(self.gh.log, [])
