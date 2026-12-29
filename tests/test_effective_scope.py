import types
import unittest
import json
import os
from unittest.mock import patch

from agentlib import effectivescope, github, ledgerstore, unstick
from agentlib.github import ACTIONS_BOT, GitHubError
import test_rounds as rounds
import fake_github as fx
import work
import review
import test_review_and_schedule as review_cases


CFG = types.SimpleNamespace(org="acme", control_repo="control")
INPUTS = {"repo": "app", "issue": 7, "epoch": "20261203T210000Z", "task_hash": "a" * 32}
AT = "2026-12-03T20:58:47Z"


def decision(move="narrow", at=AT, task_hash="a" * 32, bound=True, **changes):
    body = unstick.comment(("app", 7), "blocked", move, False, "issue", 0, "a" * 32, 123,
                           {"why": "Keep only the lookup", "done_when": "Exact path matches pass",
                            **({"task_card": "app#7", "task_hash": task_hash, "task_at": at} if bound else {})}, None)
    return dict({"body": body, "user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at}, **changes)


class GitHub:
    def __init__(self):
        self.info = {"path": ".github/workflows/tick.yml", "head_branch": "main", "event": "schedule",
                     "status": "completed", "created_at": "2026-12-03T20:55:00Z", "updated_at": "2026-12-03T21:05:00Z"}

    def repo(self, org, repo):
        return {"default_branch": "main"}

    def workflow_run(self, org, repo, run):
        return self.info


class EffectiveScope(unittest.TestCase):
    def test_unbound_legacy_narrowing_holds_instead_of_authorizing_current_task(self):
        with self.assertRaises(effectivescope.ScopeError):
            self.resolve([decision(bound=False)])
        fresh = decision(at="2026-12-03T20:59:00Z")
        self.assertEqual(self.resolve([decision(bound=False), fresh]).done_when, "Exact path matches pass")

    def test_invalid_snapshot_cutoff_and_wrong_bound_task_hold(self):
        for field, value in (("task_hash", "b" * 32), ("task_card", "other#7"), ("task_at", "invalid"),
                             ("task_at", "2026-12-03T20:59:00Z"), ("task_at", "2026-12-01T20:58:47Z")):
            row = decision()
            before = {"task_hash": "a" * 32, "task_card": "app#7", "task_at": AT}[field]
            row["body"] = row["body"].replace(json.dumps(field) + ": " + json.dumps(before), json.dumps(field) + ": " + json.dumps(value))
            with self.subTest(field=field, value=value), self.assertRaises(effectivescope.ScopeError):
                self.resolve([row])

    def resolve(self, comments, gh=None):
        with patch.object(effectivescope.runtime, "ledger_comments", return_value=comments):
            return effectivescope.resolve(gh or GitHub(), CFG, INPUTS)

    def test_current_authenticated_narrowing_binds_original_task_and_epoch(self):
        scope = self.resolve([decision()])
        self.assertEqual(scope.done_when, "Exact path matches pass")
        for field, value in (("epoch", "20261203T210100Z"), ("task_hash", "b" * 32)):
            with self.subTest(field=field), patch.object(effectivescope.runtime, "ledger_comments", return_value=[decision()]):
                with self.assertRaises(effectivescope.ScopeError):
                    changed = effectivescope.resolve(GitHub(), CFG, {**INPUTS, field: value})
                    effectivescope.check(changed, scope.digest)

    def test_forged_edited_foreign_and_pr_only_decisions_supply_no_scope(self):
        # Edited: past the two seconds every ledger reader allows (unstick.EDIT_SLACK_SECONDS).
        candidates = [decision(user={"login": "outsider"}), decision(updated_at="2026-12-03T20:58:50Z")]
        for old, new in (("card=app#7", "card=other#7"), ("where=issue", "where=pr")):
            row = decision()
            row["body"] = row["body"].replace(old, new)
            candidates.append(row)
        for row in candidates:
            with self.subTest(row=row):
                self.assertEqual(self.resolve([row]).digest, "none")

    def test_wrong_workflow_branch_event_and_lifetime_supply_no_scope(self):
        for field, value in (("path", ".github/workflows/work.yml"), ("head_branch", "topic"), ("event", "pull_request"),
                             ("created_at", "2026-12-03T22:00:00Z"), ("updated_at", "2026-12-03T19:00:00Z")):
            gh = GitHub()
            gh.info[field] = value
            with self.subTest(field=field):
                self.assertEqual(self.resolve([decision()], gh).digest, "none")

    def test_later_authenticated_decision_holds_without_adopting_future_scope(self):
        for move in ("narrow", "rule", "drop"):
            with self.subTest(move=move), self.assertRaises(effectivescope.ScopeError):
                self.resolve([decision(), decision(move, "2026-12-03T21:01:00Z")])

    def test_later_ambiguous_ruling_cannot_restore_the_original_contract(self):
        for move in ("rule", "drop", "builder"):
            with self.subTest(move=move), self.assertRaises(effectivescope.ScopeError):
                self.resolve([decision(), decision(move, "2026-12-03T20:59:00Z")])

    def test_a_move_that_keeps_the_acceptance_keeps_what_was_given_out_before_it(self):
        """The digest is another one, and the earlier one still counts: for a running attempt and for a published head.
        Never the other way round: what the ledger does not say yet covers nothing."""
        old = self.resolve([decision()])
        for move in effectivescope.KEEPS_ACCEPTANCE:
            with self.subTest(move=move):
                current = self.resolve([decision(), decision(move, "2026-12-03T21:01:00Z")])
                self.assertEqual(current.done_when, old.done_when)
                self.assertNotEqual(current.digest, old.digest)
                effectivescope.check(current, old.digest)
                self.head_published(old.digest, current)
                with self.assertRaises(effectivescope.ScopeError):
                    effectivescope.check(old, current.digest)

    def head_published(self, digest, scope):
        with patch.object(effectivescope, "published", return_value=[digest]):
            effectivescope.check_published(None, CFG, INPUTS, "e" * 40, scope)

    def test_another_narrowing_task_or_epoch_keeps_nothing_given_out_before_it(self):
        old, opened = self.resolve([decision()]), decision("open", "2026-12-03T20:59:00Z")
        again = decision(at="2026-12-03T20:59:30Z")      # the same words, decided again: another narrowing all the same
        others = {"narrowing": self.resolve([decision(), opened, again]), "none": effectivescope.Scope("none")}
        for field, value in (("epoch", "20261203T210100Z"), ("task_hash", "b" * 32)):
            rows = [decision(task_hash=value), decision("open", "2026-12-03T20:59:00Z")] if field == "task_hash" else [decision(), opened]
            with patch.object(effectivescope.runtime, "ledger_comments", return_value=rows):
                others[field] = effectivescope.resolve(GitHub(), CFG, {**INPUTS, field: value})
        for name, scope in others.items():
            with self.subTest(other=name):
                with self.assertRaises(effectivescope.ScopeError):
                    effectivescope.check(scope, old.digest)
                with self.assertRaises(effectivescope.ScopeError):
                    self.head_published(old.digest, scope)

    def test_work_saved_before_a_file_was_opened_is_carried_on(self):
        """control#4123, 2026-12-18: parked on a question, then VECTOR opened the file it asked for, and every next
        attempt refused its saved work before the model started."""
        old = self.resolve([decision()])
        later = [decision("open", "2026-12-03T20:59:00Z"), decision("writer", "2026-12-03T20:59:20Z")]
        current = self.resolve([decision(), *later])
        self.assertNotEqual(current.digest, old.digest)
        effectivescope.check(current, current.digest, old.digest)
        effectivescope.check(current, current.digest, self.resolve([decision(), later[0]]).digest)
        fresh = decision(at="2026-12-03T20:59:30Z")
        fresh["body"] = fresh["body"].replace("Exact path matches pass", "Only normalized paths match")
        renarrowed = self.resolve([decision(), later[0], fresh])
        with self.assertRaises(effectivescope.ScopeError):
            effectivescope.check(renarrowed, renarrowed.digest, old.digest)      # another narrowing: never

    def test_new_narrowing_supersedes_previous_acceptance(self):
        later = decision(at="2026-12-03T20:59:00Z")
        later["body"] = later["body"].replace("Exact path matches pass", "Only normalized paths match")
        self.assertEqual(self.resolve([decision(), later]).done_when, "Only normalized paths match")

    def test_missing_or_modified_archive_binding_cannot_bless_old_narrowed_work(self):
        scope = self.resolve([decision()])
        for expected in ("", "none", "b" * 64):
            with self.subTest(expected=expected), self.assertRaises(effectivescope.ScopeError):
                effectivescope.check(scope, expected, scope.digest)
        for archive in ("", "none", "b" * 64):
            with self.subTest(archive=archive), self.assertRaises(effectivescope.ScopeError):
                effectivescope.check(scope, scope.digest, archive)
        effectivescope.check(scope, scope.digest, scope.digest)
        effectivescope.check(effectivescope.Scope("none"), "none", "")

    def test_failed_ledger_read_does_not_fall_back_to_original_contract(self):
        with patch.object(effectivescope.runtime, "ledger_comments", side_effect=GitHubError(503, "GET", "issues", "unavailable")):
            with self.assertRaises(GitHubError):
                effectivescope.resolve(GitHub(), CFG, INPUTS)


class ScopeRound(rounds.Replay):
    CASE = "acme-site-3136"

    def setUp(self):
        super().setUp()
        self.control.add_repo(fx.CONTROL)
        at = "2026-11-27T18:58:00Z"
        row = decision(at=at, task_hash=self.task)
        self.control.state_issue("Unstick", 90, [row])
        fx.register(123, "tick.yml", created="2026-11-27T18:55:00Z", updated="2026-11-27T18:59:00Z")
        self.scope_outputs = {}
        self.changed_at, self.change = "", "rule"
        self.repeat_finish = False

    def job(self, run, name, inputs, step, **env):
        if step in ("verify", "review", "finish"):
            env["SCOPE_DIGEST"] = self.scope_outputs[run]
        if step == self.changed_at:
            self.control.comment_map[(fx.CONTROL, 90)].append(decision(self.change, "2026-11-27T19:01:00Z"))
        result = super().job(run, name, inputs, step, **env)
        if step == "finish" and self.repeat_finish and self.case["rounds"][self.round_no - 1]["gate"].get("verdict") == "approve":
            super().job(run, name, inputs, step, **env)
        if step == "prepare":
            self.scope_outputs[run] = result[1]["scope_digest"]
        return result

    def test_scope_survives_real_git_rounds_and_reaches_writer_gate_and_session(self):
        self.repeat_finish = True
        self.replay()
        self.assertEqual(len(self.published()), 2)
        bindings = [c for rows in self.control.comment_map.values() for c in rows if c["body"].startswith("<!-- agent-effective-scope ")]
        self.assertEqual(len(bindings), 1)
        for text in self.prompts["author"] + self.prompts["gate"]:
            self.assertIn("Exact path matches pass", text)
        with open(os.path.join(self.tmp.name, "601", "agent", "agent-area", work.TICKET_FILE)) as handle:
            ticket = json.load(handle)
        self.assertEqual(ticket["scope_digest"], self.scope_outputs[601])
        verdicts = [rounds.markers.parse_review_marker(c["body"]) for rows in self.control.comment_map.values() for c in rows]
        verdicts = [row for row in verdicts if row and row.get("verdict") in ("approve", "request_changes")]
        self.assertTrue(verdicts)
        self.assertTrue(all(row.get("scope") == self.scope_outputs[601] for row in verdicts))
        self.assertEqual(ticket["original_text"], self.case["issue"]["body"])
        self.assertIn("Exact path matches pass", ticket["text"])

    def test_a_file_opened_while_the_run_goes_does_not_stop_it(self):
        """The writer worked, and VECTOR opened a file of the ticket before the checks, the review or the push."""
        for phase in ("verify", "review", "finish"):
            with self.subTest(phase=phase):
                self.doCleanups()
                self.setUp()
                self.case = json.loads(json.dumps(self.case))
                self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
                self.changed_at, self.change = phase, "open"
                self.one_run(601, self.first_inputs())
                self.assertEqual(len(self.published()), 1)
                inputs = {"repo": "app", "issue": 7, "epoch": self.first_inputs()["epoch"], "task_hash": self.task}
                now = effectivescope.resolve(self.control, fx.cfg(), inputs)
                self.assertIn(self.scope_outputs[601], now.earlier)
                bindings = [c["body"] for rows in self.control.comment_map.values() for c in rows if c["body"].startswith("<!-- agent-effective-scope ")]
                self.assertEqual(len(bindings), 1)
                self.assertIn(f"digest={now.digest} ", bindings[0], "published under what the ledger says by then")

    def test_new_authenticated_ruling_prevents_verify(self):
        from test_scope_hold import run_held
        run_held(self, "verify")
        self.assertEqual(self.prompts["gate"], [])
        self.assertEqual(self.published(), [])
        self.assertEqual(self.outputs.get("keep"), "true")

    def test_new_authenticated_ruling_prevents_publication_after_gate(self):
        from test_scope_hold import run_held
        run_held(self, "finish")
        self.assertEqual(len(self.prompts["gate"]), 1)
        self.assertEqual(self.published(), [])
        self.assertEqual(self.outputs.get("keep"), "true")

    def test_bound_review_only_archive_resumes_without_author_credentials(self):
        rounds.ReviewerUnavailable.test_unavailable_review_keeps_commits_and_retries_without_the_writer(self)
        self.assertEqual(self.scope_outputs[951], self.scope_outputs[952])

    def test_failed_scope_storage_keeps_approved_commits_without_push_or_writer_retry(self):
        self.case = json.loads(json.dumps(self.case))
        self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        comment = self.control.comment

        def fail_marker(org, repo, number, body):
            if body.startswith("<!-- agent-effective-scope "):
                raise GitHubError(503, "POST", "comments", "unavailable")
            return comment(org, repo, number, body)

        with patch.object(self.control, "comment", side_effect=fail_marker):
            dispatched, archive, verified = self.one_run(951, self.first_inputs())
        self.assertIsNone(dispatched)
        self.assertEqual(self.outputs.get("keep"), "true")
        self.assertEqual(self.published(), [])
        self.assertTrue(os.path.isfile(archive))
        self.job(951, "finish", self.first_inputs(), "kept", KEPT_ID="9511")
        entries = rounds.markers.kept_entries([c for rows in self.control.comment_map.values() for c in rows], ACTIONS_BOT)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["head"], verified["head_sha"])
        self.assertTrue(entries[0]["pending_review"])
        line = entries[0]
        prior = f"{line['run']}.{line['archive']}.{line['sha256']}.{line['head']}.{line['base']}.{line['contract']}"
        resumed = dict(self.first_inputs(), attempt=2, round=2, prior=prior, reason="resume")
        self.case["rounds"][1]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        with patch.dict(rounds.ENV, {"AGENT_ACCOUNT_COUNT": "0"}):
            _next, _archive, retried = self.one_run(952, resumed, archive, author_token="")
        self.assertEqual(len(self.prompts["author"]), 1)
        self.assertEqual(retried["head_sha"], verified["head_sha"])
        self.assertEqual(len(self.published()), 1)


class PublishedScope(review_cases.Base):
    module = review

    def setUp(self):
        super().setUp()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=fx.SHA, IN_ACCOUNT="1", IN_EPOCH=fx.EPOCH)
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 7), title="Lookup", body="Closes #7")
        self.gh.items["app"] = [dict(fx.issue(7, title="Lookup"), body="Original integration")]
        self.control.add_repo(fx.CONTROL)
        self.control.state_issue("Unstick", 90, [decision(at="2026-11-27T18:58:00Z", task_hash=rounds.markers.task_hash("Lookup", "Original integration"))])
        fx.register(123, "tick.yml", created="2026-11-27T18:55:00Z", updated="2026-11-27T18:59:00Z")
        self.inputs = {"repo": "app", "issue": 7, "epoch": fx.EPOCH, "task_hash": rounds.markers.task_hash("Lookup", "Original integration")}
        self.scope = effectivescope.resolve(self.control, fx.cfg(), self.inputs)
        fx.register(334, "work.yml", "work app#7 new a1", created=fx.ago(minutes=5), status="in_progress")
        body = effectivescope.publication_marker(self.inputs, self.scope, fx.SHA, 334)
        self.binding = fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=1))
        self.control.state_issue("Reviews", 91, [self.binding])

    def test_exact_published_head_receives_saved_narrowing(self):
        self.assertEqual(review.fetch(), 0)
        self.assertEqual(self.outputs["scope_digest"], self.scope.digest)
        self.assertIn(self.scope.done_when, self.get("agent-review", "prompt.md"))

    def test_legacy_wrong_head_edited_and_foreign_marker_cannot_authorize_review(self):
        for mutation in ("missing", "head", "edited", "author", "workflow"):
            with self.subTest(mutation=mutation):
                row = dict(self.binding)
                if mutation == "head":
                    row["body"] = row["body"].replace(fx.SHA, fx.SHA2)
                if mutation == "edited":
                    row["updated_at"] = "2026-11-27T20:00:01Z"
                if mutation == "author":
                    row["user"] = {"login": "outsider"}
                if mutation == "workflow":
                    self.control.bad_runs[334] = {**fx.RUN_INFOS[334], "path": ".github/workflows/other.yml"}
                self.control.comment_map[(fx.CONTROL, 91)] = [] if mutation == "missing" else [row]
                with self.assertRaises(effectivescope.ScopeError):
                    review.fetch()
                self.control.bad_runs.pop(334, None)

    def test_superseding_ruling_prevents_standalone_approval_record(self):
        review.fetch()
        self.control.comment_map[(fx.CONTROL, 90)].append(decision("rule", "2026-11-27T19:01:00Z"))
        self.put("agent-review", "engine.json", {"status": "ok", "engine": "claude"})
        changed = json.loads(self.get("agent-review", "meta.json"))["changed"]
        self.put("agent-review", "answer.txt", fx.answer("approve", "low", ["The change satisfies the narrowed task."], reviewed=changed))
        with patch.dict(os.environ, {"SCOPE_DIGEST": self.scope.digest}), self.assertRaises(effectivescope.ScopeError):
            review.report()
        self.assertEqual(self.control.did("comment"), [])

    def test_standalone_verdict_records_the_reviewed_scope(self):
        review.fetch()
        self.put("agent-review", "engine.json", {"status": "ok", "engine": "claude"})
        changed = json.loads(self.get("agent-review", "meta.json"))["changed"]
        self.put("agent-review", "answer.txt", fx.answer("approve", "low", ["The change satisfies the narrowed task."], reviewed=changed))
        with patch.dict(os.environ, {"SCOPE_DIGEST": self.scope.digest}):
            review.report()
        records = [rounds.markers.parse_review_marker(row[3]) for row in self.control.did("comment")]
        approvals = [row for row in records if row and row.get("verdict") == "approve"]
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0].get("scope"), self.scope.digest)


class OnTheForge(review_cases.Base):
    """The same read of a ticket's change on the lab's forge, where nothing can ask GitHub: the ledgers are the store's copy, all there or not there."""
    module = review
    TASK = rounds.markers.task_hash("Lookup", "Original integration")

    def setUp(self):
        super().setUp()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=fx.SHA, IN_ACCOUNT="1", IN_EPOCH=fx.EPOCH, IN_TASK_HASH=self.TASK, AGENT_RUN_PLACE="forge")
        os.environ.pop("CONTROL_TOKEN", None)
        self.tokens["CONTROL_TOKEN"] = github.NoGitHub("this run is on the lab forge")
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 7), title="Lookup", body="Closes #7")
        self.gh.items["app"] = [dict(fx.issue(7, title="Lookup"), body="Original integration")]

    def store(self, **ledgers):
        """The store's copy of these ledgers: {name: the lines' texts}."""
        MONTHS = ledgerstore.months_back(fx.NOW, 6)
        line = lambda n, text: {"seq": n, "key": "st-" + f"{n:032x}", "comment_id": 10 ** 15 + n, "body": text, "author": ACTIONS_BOT, "at": fx.ago(minutes=90 - n),  # noqa: E731
                                "mirror_issue": None, "month": "2026-11", "writer": {"workflow": "work.yml", "run": 334}, "direct": True}
        part = lambda name, texts: {"schema": 1, "ledger": name, "months": MONTHS, "fetched_at": fx.ago(), "revokes": [],  # noqa: E731
                                    "sources": [{"source": "store", "from": None, "to": None}],
                                    "complete": {"at": fx.ago(minutes=5), "watermark": 0, "months": MONTHS, "refused": [], "edits": MONTHS},
                                    "lines": [line(n, text) for n, text in enumerate(texts, 1)]}
        return patch.object(review.runtime, "STORE_LEDGERS", {name: part(name, texts) for name, texts in ledgers.items()})

    def test_the_contract_comes_from_the_store(self):
        contract = rounds.markers.contract_marker("original", "app", 7, self.TASK, 334) + "\nExact path matches, and nothing else."
        with self.store(reviews=[contract], unstick=[]):
            self.assertEqual(review.fetch(), 0)
        prompt = self.get("agent-review", "prompt.md")
        self.assertIn("Exact path matches, and nothing else.", prompt)
        self.assertNotIn("acceptance contract is not on record", prompt)

    def test_a_ledger_that_is_not_there_is_never_an_empty_one(self):
        for ledgers in (None, {}, {"unstick": []}, {"reviews": []}):
            with self.subTest(ledgers=ledgers), patch.object(review.runtime, "STORE_LEDGERS", None) if ledgers is None else self.store(**ledgers):
                with self.assertRaises(GitHubError):
                    review.fetch()
                self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "agent-review", "prompt.md")))
