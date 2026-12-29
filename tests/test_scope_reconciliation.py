"""Existing-head transitions preserve provenance and spend reviews, never writers."""
import copy
import unittest
from datetime import timedelta
from unittest import mock

import act
import fake_github as fx
import test_posted_verdict_scope as posted
import test_unstick
from agentlib import controlpaths, effectivescope, planner, reviewguard, scopeanchor, scopereconcile, unstick, unstickplan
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

    def test_reconciliation_checks_the_ticket_as_github_has_it_now(self):
        """ticket 4476: memory still has the text the reconciliation was made on; GitHub has an edit since (one GitHub's
        edit history hasn't shown yet). The check reads GitHub (`fresh_issue`) and refuses."""
        gh = self.gh
        github_before = gh.issue
        old = github_before(self.cfg.org, "app", 7)
        edited = lambda owner, repo, number: (dict(github_before(owner, repo, number), body=(old.get("body") or "") + " And also turn the sign-in off.")  # noqa: E731
                                              if (repo, number) == ("app", 7) else github_before(owner, repo, number))

        class Remembering:
            def __getattr__(self, name):
                return getattr(gh, name)

            def issue(self, owner, repo, number):
                return old if (repo, number) == ("app", 7) else edited(owner, repo, number)

            def fresh_issue(self, owner, repo, number):
                return edited(owner, repo, number)

        with self.assertRaises(effectivescope.ScopeError):
            scopereconcile.validate(Remembering(), gh, self.cfg, self.receipt, self.fields)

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

    # A commit has one review as narrowed: refused, the next narrow closes it and the ticket starts afresh.
    CARD = {"repo": "app", "issue": 7, "pr": 0, "where": "issue", "card": "app#7", "class": "needs_file", "path": "tests/test_x.py",
            "labels": ["agent-ready"], "refiled": False, "title": "Task", "stop": "Stopped"}

    def refused(self, scope=None):
        """The commit's review as narrowed asked for changes; `scope`: the review was of another scope."""
        self.append()
        publication = self.gh.comment_map[(fx.CONTROL, 2)][-1]
        self.case.result("request_changes", scope or self.receipt.id)
        self.gh.comment_map[(fx.CONTROL, 2)].append(publication)

    def narrow_again(self):
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        instance.run()
        instance.actions.clear()
        fields = {key: value for key, value in self.fields.items() if key != "reconcile"} | {"why": "Leave the test alone", "done_when": "The parser alone changes"}
        instance.unstick_move(self.CARD, "narrow", fields, "f" * 32)
        action, = instance.actions
        return action

    def test_a_commit_refused_as_narrowed_is_not_reviewed_again(self):
        self.refused()
        action = self.narrow_again()
        self.assertEqual((action["where"], action["pr"], action["close_head"], "reconcile" in action["fields"]), ("issue", 12, fx.SHA, False))
        self.assertIn("The review refused pull request #12 as last narrowed, so that is closed. It starts again on that.", action["line"])

    def test_a_commit_no_review_refused_as_narrowed_is_still_reviewed(self):
        """Its review as narrowed is still to come, gave no answer, or was of the scope before."""
        for case in ("waits", "no answer", "the scope before"):
            with self.subTest(case=case):
                self.setUp()
                if case == "waits":
                    self.append()
                elif case == "no answer":
                    self.refused()
                    row = self.gh.comment_map[(fx.CONTROL, 2)][-2]
                    row["body"] = row["body"].replace("verdict=request_changes", "verdict=unavailable")
                else:
                    self.refused(scope=self.old)
                action = self.narrow_again()
                self.assertNotIn("close_head", action)
                self.assertIn("reconcile", action["fields"])

    def test_a_commit_that_conflicts_or_is_red_is_closed_not_left_waiting(self):
        """2026-12-26: a review as narrowed needs green checks and a clean merge, and no writer may bring them about."""
        for case, words in (("conflict", "Pull request #12 conflicts with its base branch, so it can't be reviewed as narrowed, so that is closed."),
                            ("checks", "The checks of pull request #12 failed, so it can't be reviewed as narrowed, so that is closed.")):
            with self.subTest(case=case):
                self.setUp()
                self.spoil(case)
                action = self.narrow_again()
                self.assertEqual((action["where"], action["pr"], action["close_head"], "reconcile" in action["fields"]), ("issue", 12, fx.SHA, False))
                self.assertIn(words, action["line"])
                self.gh.log.clear()
                self.act_on(action)
                self.assertEqual([row[:3] for row in self.gh.log][:2], [("comment", "app", 12), ("close_pull", "app", 12)])

    def test_a_commit_the_forge_approves_never_again_is_closed(self):
        """Its approval was taken back there (planner `taken_back_words`): another review as narrowed could land nothing."""
        both = tuple(mock.Mock(run=run, at=fx.NOW, reasons=["app/x.py:3: say it"]) for run in (1, 2))
        for there, klass, found, closes in ((True, "same_commit", both, True), (False, "same_commit", both, False), (True, "needs_file", both, False), (True, "same_commit", None, False)):
            with self.subTest(there=there, klass=klass, found=bool(found)):
                self.setUp()
                with mock.patch.object(unstickplan.homes, "on_forge", return_value=there), mock.patch.object(planner._Planner, "approved_again", return_value=found), \
                        mock.patch.dict(self.CARD, {"class": klass}):
                    action = self.narrow_again()
                self.assertEqual(("close_head" in action, "reconcile" in action["fields"]), (closes, not closes))
                if closes:
                    self.assertIn("Pull request #12 can't land at its commit, whose approval was taken back, so that is closed. It starts again on that.", action["line"])

    def test_only_a_person_s_own_word_keeps_it_open(self):
        """2026-12-27: VECTOR narrowed six tickets 13 times and nothing was closed: the engine had opened two of the pull
        requests again itself, to have their checks run, and had put the mark for a person's merge on the other four."""
        mark, jobs = controlpaths.GATED_LABEL, "example-jobs[bot]"
        turn = lambda event, who, **more: {"event": event, "actor": {"login": who} if who else None, "created_at": fx.ago(hours=3), **more}
        put = lambda who: turn("labeled", who, label={"name": mark})
        again, merges = "a person opened the pull request again", f"it carries `{mark}` (a gated engine path, or a person's hold): a person merges it"
        cases = (("the bot opened it again", [turn("closed", self.cfg.bot_login), turn("reopened", self.cfg.bot_login)], False, False, ""),
                 ("the jobs' App did", [turn("closed", jobs), turn("reopened", jobs)], False, False, ""),
                 ("a person did, and the bot after", [turn("reopened", fx.OWNER), turn("reopened", self.cfg.bot_login)], False, False, again),
                 ("nobody is named", [turn("reopened", None)], False, False, again),
                 ("the bot's own mark", [put(self.cfg.bot_login)], True, False, ""),
                 ("a person's hold", [put(fx.OWNER)], True, False, merges),
                 ("the bot's, and a person's after", [put(self.cfg.bot_login), put(fx.OWNER)], True, False, merges),
                 ("another App's", [put(jobs)], True, False, merges),
                 ("its history doesn't say", [], True, False, merges),
                 ("the ticket itself is held", [put(self.cfg.bot_login)], True, True, f"its issue is held (`{mark}`): a person merges it"))
        for case, events, marked, held, why in cases:
            with self.subTest(case=case):
                self.setUp()
                self.spoil("conflict")
                action = self.narrow_again()
                self.gh.events[("app", 12)] = events
                if marked:
                    self.gh.pulls[("app", 12)]["labels"].append({"name": mark})
                if held:
                    self.gh.items["app"].append({**self.gh.issue("acme", "app", 7), "labels": [{"name": "agent-ready"}, {"name": mark}]})
                self.gh.log.clear()
                actor = self.act_on(action)
                closed = [row[:3] for row in self.gh.log if row[0] == "close_pull"]
                self.assertEqual(closed, [] if why else [("close_pull", "app", 12)])
                if why:
                    self.assertEqual(self.gh.log, [], "nothing else is written either")
                    self.assertIn(f"pull request #12 was to be closed, but {why}; VECTOR reads the ticket again", str(actor.results))

    def test_checks_that_run_or_a_merge_not_worked_out_close_nothing(self):
        for case in ("running", "cancelled", "not worked out"):
            with self.subTest(case=case):
                self.setUp()
                self.spoil(case)
                action = self.narrow_again()
                self.assertNotIn("close_head", action)
                self.assertIn("reconcile", action["fields"])

    def test_a_pull_request_that_stands_on_its_scope_is_vectors_to_move(self):
        """Its ticket says it has a pull request, so nobody asked VECTOR about it (2026-12-26: one stood so for five days)."""
        self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA2         # a commit no run published
        policy = test_unstick.pol()
        for later, offered in ((0, False), (120, True)):
            instance = planner._Planner(self.cfg, self.gh, fx.NOW + timedelta(minutes=later), 2, (), ghost_policy={"policy": policy, "autostart": True}, lead={"policy": policy})
            instance.run()
            self.assertIn(("scope", "acceptance scope held: the published head has no matching authenticated acceptance scope"),
                          [(w["kind"], w["why"]) for w in instance.waiting if w["number"] == 12])
            self.assertEqual(("app", 7) in instance.cannot_pass_holds, offered, f"{later} minutes later")

    def test_vector_is_asked_about_one_that_cannot_have_its_review(self):
        """From the hold to the offer: its commit is red, conflicts or was refused as narrowed, or VECTOR opened a file after its
        narrowing. The checks that still run and the first hour ask nothing, and one labelled stuck is a stop already."""
        policy = test_unstick.pol()
        for case in ("checks", "conflict", "refused", "opened after", "running", "stuck"):
            with self.subTest(case=case):
                self.setUp()
                if case == "refused":
                    self.refused()
                else:
                    self.append()
                    self.spoil("checks" if case in ("opened after", "stuck") else case)
                self.gh.items["app"].append({**self.gh.issue("acme", "app", 7), "labels": [{"name": name} for name in ("agent-ready", *(("agent-stuck",) if case == "stuck" else ()))],
                                                  "user": {"login": self.cfg.bot_login}})
                if case == "opened after":
                    fields = {"why": "It needs that test", "done_when": "", "title": "", "open_path": "tests/test_x.py", "open_epoch": fx.EPOCH,
                              "task_card": "app#7", "task_hash": self.case.task, "task_at": fx.ago(minutes=5)}
                    body = unstick.comment(("app", 7), "needs_file", "open", False, "issue", 0, "d" * 32, fx.TICK_RUN, fields, None)
                    self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(body, user=ACTIONS_BOT, at=fx.ago(seconds=30)))
                for later in (0, 120):
                    instance = planner._Planner(self.cfg, self.gh, fx.NOW + timedelta(minutes=later), 2, (), ghost_policy={"policy": policy, "autostart": True}, lead={"policy": policy})
                    instance.run()
                    if case == "stuck":
                        self.assertEqual(instance.cannot_pass_holds, {})
                        continue
                    cards = {entry["card"]: entry for entry in instance.unstick_queue}
                    self.assertEqual("app#7" in cards, bool(later) and case != "running", (later, instance.waiting))
                if case not in ("running", "stuck"):
                    self.assertIn("narrow", cards["app#7"]["moves"])
                    self.assertTrue(cards["app#7"]["stop"].endswith("a narrow now closes it, and a writer starts afresh."), cards["app#7"]["stop"])

    def spoil(self, case):
        if case in ("conflict", "not worked out"):
            self.gh.pulls[("app", 12)]["mergeable"] = False if case == "conflict" else None
        else:
            self.gh.checks[("app", fx.SHA)] = [fx.check("ci", *{"checks": ("completed", "failure"), "running": ("in_progress", None), "cancelled": ("completed", "cancelled")}[case])]

    def act_on(self, action):
        with mock.patch.object(act.runtime, "now", return_value=fx.NOW):
            actor = act.Actor(self.cfg, self.gh, self.gh, "main")
            actor.unstick({**action, "klass": action["klass"]})
        return actor

    def test_act_closes_the_pull_request_first_and_then_starts_the_ticket_afresh(self):
        self.refused()
        action = self.narrow_again()
        # Its stop label went on after the plan read the ticket.
        self.gh.items["app"].append({**self.gh.issue("acme", "app", 7), "labels": [{"name": "agent-ready"}, {"name": "agent-blocked"}]})
        self.act_on(action)
        done = [row[:3] for row in self.gh.log]
        self.assertEqual(done, [("comment", "app", 12), ("close_pull", "app", 12), ("comment", fx.CONTROL, 90), ("comment", "app", 7),
                                ("remove_label", "app", 7), ("remove_label", "app", 7), ("add_labels", "app", 7)])
        # The next round: the ledger's line, the pull request closed, the start label on again. A writer starts, on the new words.
        text = next(row[3] for row in self.gh.log if row[:3] == ("comment", fx.CONTROL, 90))
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(text, user=ACTIONS_BOT, at=fx.ago(seconds=40)))
        self.gh.pulls[("app", 12)]["state"] = "closed"
        self.gh.branch_pulls[("app", "agent/issue-7")] = []
        self.gh.items["app"] = [{**item, "labels": [{"name": "agent-ready"}]} for item in self.gh.items["app"] if item["number"] == 7]
        self.gh.events[("app", 7)] += [{**fx.labeled("agent-ready", at=fx.ago(seconds=21)), "event": "unlabeled"}, fx.labeled("agent-ready", at=fx.ago(seconds=20))]
        plan = self.plan()
        self.assertEqual(self.case.kinds(plan), ["work"], plan["waiting"])
        epoch = next(a["epoch"] for a in plan["actions"] if a["type"] == "work")
        scope = effectivescope.resolve(self.gh, self.cfg, {**self.case.inputs, "epoch": epoch})
        self.assertEqual((scope.done_when, scope.reconciliation), ("The parser alone changes", ""))

    def test_act_closes_nothing_that_changed_or_that_a_person_or_the_queue_has(self):
        for case in ("new commit", "opened again", "held", "queued", "another's"):
            with self.subTest(case=case):
                self.setUp()
                self.refused()
                action = self.narrow_again()
                pull = self.gh.pulls[("app", 12)]
                if case == "new commit":
                    pull["head"]["sha"] = fx.SHA2
                elif case == "opened again":
                    self.gh.events[("app", 12)] = [{"event": "reopened", "created_at": fx.ago(minutes=1), "actor": {"login": fx.OWNER}}]
                elif case == "held":
                    pull["labels"] = [*(pull.get("labels") or []), {"name": "agent-gated-path"}]
                elif case == "queued":
                    pull["labels"] = [*(pull.get("labels") or []), {"name": act.mergequeue.LABEL}]
                else:
                    pull["user"] = {"login": fx.OWNER}
                self.gh.log.clear()
                actor = self.act_on(action)
                self.assertEqual(self.gh.log, [])
                self.assertIn("VECTOR reads the ticket again", actor.results[-1][2])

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
