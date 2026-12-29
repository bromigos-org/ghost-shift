"""Publication and retained artifact anchors are reverified, not trusted hints."""
import copy
import hashlib
import io
import json
import unittest
import zipfile
from dataclasses import asdict

import fake_github as fx
import test_scope_reconciliation as lifecycle
from agentlib import effectivescope, keptverdict, markers, planner, scopeanchor, scopereconcile, unstick


# Kept verdicts are GitHub's (keptverdict.none_here): these tests are of a job at
# GitHub wherever they run, the lab forge's CI included. Set by hand, not by a
# patcher: a test's `mock.patch.stopall` would end that.
_AT_GITHUB = {"AGENT_RUN_PLACE": "", "GITHUB_SERVER_URL": "https://github.com"}
_BEFORE = {}


def setUpModule():
    environ = __import__("os").environ
    _BEFORE.update({name: environ.get(name) for name in _AT_GITHUB})
    environ.update(_AT_GITHUB)


def tearDownModule():
    environ = __import__("os").environ
    for name, value in _BEFORE.items():
        if value is None:
            environ.pop(name, None)
        else:
            environ[name] = value


class Anchors(unittest.TestCase):
    def setUp(self):
        self.case = lifecycle.Reconciliation()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.gh, self.cfg = self.case.gh, self.case.cfg

    def test_kept_v2_none_scope_is_strong_but_legacy_wrong_digest_and_wrong_run_are_not(self):
        target = self.case.target
        self.gh.comment_map[(fx.CONTROL, 2)].clear()
        run = fx.review_run("app", 12, fx.SHA)
        self.gh.bad_runs[run] = dict(fx.RUN_INFOS[run], conclusion="failure")
        body = fx.ledger("app", 7, fx.SHA, "approve", "low", run=run)["body"]
        binding = keptverdict.Binding(target.task_hash, target.epoch, "none")
        document = keptverdict.document(run, "app", 12, 7, fx.SHA, body, "rate limited", binding=binding)
        def save(value):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(keptverdict.FILE, json.dumps(value))
            raw = buffer.getvalue()
            artifact = {"id": 600, "created_at": fx.ago(minutes=10), "name": keptverdict.ARTIFACT + "-" + "a" * 16, "digest": "sha256:" + hashlib.sha256(raw).hexdigest()}
            self.gh.artifacts[(run, keptverdict.ARTIFACT)] = (artifact, raw)
            return artifact
        artifact = save(document)
        anchor = scopeanchor.discover(self.gh, self.cfg, target, (run,))
        self.assertEqual((anchor.kind, anchor.run, anchor.scope, anchor.artifact), ("kept-verdict", run, "none", 600))
        scopeanchor.verify(self.gh, self.cfg, target, anchor)
        self.gh.comment_map[(fx.CONTROL, 90)].clear()
        fields = {key: value for key, value in self.case.fields.items() if key != "reconcile"}
        receipt = scopereconcile.make(self.gh, self.cfg, target, anchor, "app#7", "e" * 32, fields)
        fields["reconcile"] = receipt.document()
        row = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 12, receipt.request, fx.TICK_RUN, fields, None)
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(row, user=fx.ACTIONS_BOT, at=fx.ago(minutes=1)))
        self.gh.runs.append(dict(fx.RUN_INFOS[run], conclusion="failure"))
        self.assertEqual(self.case.kinds(), ["review"], "the old saved approval remains intact but is not replayed under new acceptance")
        self.assertEqual(keptverdict.read(self.gh.artifacts[(run, keptverdict.ARTIFACT)][1], artifact, run, "app", 12, 7, fx.SHA)[0].binding, binding)
        for defect in ("legacy", "digest", "run", "task", "head"):
            with self.subTest(defect=defect):
                artifact = save(document)
                self.gh.bad_runs[run] = dict(fx.RUN_INFOS[run], conclusion="failure")
                if defect == "legacy":
                    save({**document, "binding": None})
                elif defect == "digest":
                    artifact["digest"] = "sha256:" + "f" * 64
                elif defect == "run":
                    self.gh.bad_runs[run]["head_branch"] = "untrusted"
                elif defect == "task":
                    save({**document, "binding": {**asdict(binding), "task_hash": "f" * 32}})
                else:
                    save({**document, "sha": fx.SHA2})
                with self.assertRaises(effectivescope.ScopeError):
                    scopeanchor.verify(self.gh, self.cfg, target, anchor)

    def test_publication_wrong_author_edit_branch_lifetime_and_missing_provenance_hold(self):
        original = copy.deepcopy(self.gh.comment_map[(fx.CONTROL, 2)][-1])
        run = self.case.anchor.run
        for defect in ("author", "edited", "branch", "lifetime", "future", "missing"):
            with self.subTest(defect=defect):
                row = copy.deepcopy(original)
                self.gh.comment_map[(fx.CONTROL, 2)] = [row]
                self.gh.bad_runs.pop(run, None)
                if defect == "author":
                    row["user"]["login"] = "mallory"
                elif defect == "edited":
                    row["updated_at"] = fx.ago(seconds=1)
                elif defect == "branch":
                    self.gh.bad_runs[run] = dict(fx.RUN_INFOS[run], head_branch="feature")
                elif defect == "lifetime":
                    row["created_at"] = fx.ago(days=5)
                elif defect == "future":
                    row["created_at"] = fx.ago(minutes=-1)
                else:
                    self.gh.comment_map[(fx.CONTROL, 2)] = []
                with self.assertRaises(effectivescope.ScopeError):
                    scopeanchor.verify(self.gh, self.cfg, self.case.target, self.case.anchor)

    def test_with_the_stores_copy_the_anchor_is_read_by_id_and_an_edit_on_github_still_holds(self):
        """2026-12-21: verify and discover read the Reviews ledger whole, about 25 pages in every work
        run's publish. With the store's copy they take it as an index only (ledgerread.matching): the
        anchor line is GitHub's own, read by its id, so an edit made on GitHub after the copy holds
        (#4507's rule: the store's text is never trusted for an edit-sensitive read)."""
        from datetime import timedelta
        from unittest import mock
        from agentlib import ledgerread, ledgerstore, runtime

        rows = self.gh.comment_map[(fx.CONTROL, 2)]
        # As GitHub has them: each comment its own id, and the issue it is on (the fake gives neither).
        for n, row in enumerate(rows):
            row.update(id=7000 + n, issue_url=f"https://api.github.com/repos/acme/{fx.CONTROL}/issues/2")
        title = next(i["title"] for i in self.gh.control_issues if i["number"] == 2)
        lines = [dict(entry, seq=n + 1) for n, entry in enumerate(ledgerstore.mirror_lines(copy.deepcopy(rows), {2: title}))]
        month = title.split()[-1]
        months = ledgerstore.months_back(fx.NOW, 2)
        part = {"schema": 1, "ledger": "reviews", "months": months, "fetched_at": markers.iso(fx.NOW), "lines": lines,
                "complete": {"at": markers.iso(fx.NOW - timedelta(minutes=5)), "watermark": max(r["id"] for r in rows), "months": months, "refused": []}}
        self.assertIn(month, months)
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = {"reviews": part}
        anchor_row = next(r for r in rows if effectivescope._PUBLISHED.fullmatch(r.get("body") or ""))
        by_id = []
        whole = mock.patch.object(runtime, "ledger_comments", side_effect=AssertionError("no whole read of the Reviews ledger"))
        # GitHub's own comment by its id, as it is on GitHub at the time of the read.
        github = mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: by_id.append(cid) or copy.deepcopy(anchor_row))
        with whole, github:
            scopeanchor.verify(self.gh, self.cfg, self.case.target, self.case.anchor)
            self.assertEqual(scopeanchor.discover(self.gh, self.cfg, self.case.target).run, self.case.anchor.run)
            self.assertTrue(by_id, "the anchor line read again from GitHub by its id")
            anchor_row["updated_at"] = fx.ago(seconds=1)       # edited on GitHub after the copy
            with self.assertRaises(effectivescope.ScopeError):
                scopeanchor.verify(self.gh, self.cfg, self.case.target, self.case.anchor)

    def test_receipt_parse_and_canonical_mapping_reject_arbitrary_card(self):
        fields = self.case.fields
        for changed in ("id", "target", "anchor", "card", "request"):
            with self.subTest(changed=changed):
                raw = copy.deepcopy(self.case.receipt.document())
                if changed == "id":
                    raw["id"] = "f" * 64
                elif changed == "target":
                    raw["target"]["issue"] = True
                elif changed == "anchor":
                    raw["anchor"]["extra"] = "ignored?"
                elif changed == "card":
                    raw["card"] = "app#99"
                    raw["id"] = scopereconcile.digest({key: value for key, value in raw.items() if key != "id"})
                else:
                    raw["request"] = "not a request"
                with self.assertRaises(effectivescope.ScopeError):
                    receipt = scopereconcile.Receipt.parse(raw)
                    scopereconcile.validate(self.gh, self.gh, self.cfg, receipt, fields)
        receipt = scopereconcile.make(self.gh, self.cfg, self.case.target, self.case.anchor, "app#12", "e" * 32, fields)
        scopereconcile.validate(self.gh, self.gh, self.cfg, receipt, fields)
        fields = {**fields, "reconcile": receipt.document()}
        row = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 12, receipt.request, fx.TICK_RUN, fields, None)
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(row, user=fx.ACTIONS_BOT, at=fx.ago(minutes=1)))
        self.assertTrue(effectivescope.has_narrowing(self.gh, self.cfg, "app", 7))
        self.assertEqual(self.case.kinds(), ["review"])

    def test_producer_attaches_anchor_and_holds_without_one(self):
        instance = planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())
        instance.run()
        instance.actions.clear()
        card = {"repo": "app", "issue": 7, "pr": 12, "where": "pr", "card": "app#7", "class": "blocked",
                "labels": [], "refiled": False, "title": "Task", "stop": "Stopped"}
        fields = {key: value for key, value in self.case.fields.items() if key != "reconcile"}
        instance.unstick_move(card, "narrow", fields, "e" * 32)
        action, = instance.actions
        self.assertEqual((action["type"], action["where"], action["issue"], action["pr"]), ("unstick", "issue", 7, 12))
        self.assertEqual(action["fields"]["reconcile"], self.case.receipt.document())
        instance.actions.clear()
        self.gh.comment_map[(fx.CONTROL, 2)].clear()
        self.assertFalse(instance.unstick_move(card, "narrow", fields, "e" * 32))
        self.assertEqual(instance.actions, [])
        self.assertIn("publication or bound kept verdict", instance.waiting[-1]["why"])

    def test_duplicate_ticks_active_review_cooldown_and_cap_are_bounded(self):
        self.case.append()
        self.assertEqual(self.case.kinds(), ["review"])
        self.assertEqual(self.case.kinds(), ["review"])
        run = fx.review_run("app", 12, fx.SHA)
        self.gh.runs.append(dict(fx.RUN_INFOS[run], status="in_progress"))
        self.assertEqual(self.case.kinds(), [])
        self.gh.runs.clear()
        publication = self.gh.comment_map[(fx.CONTROL, 2)][-1]
        row = fx.ledger("app", 7, fx.SHA, "unavailable", "unknown", run=run, at=fx.ago(minutes=1), error="timeout")
        row["body"] = row["body"].replace(" -->", f" scope={self.case.receipt.id} -->", 1)
        self.gh.comment_map[(fx.CONTROL, 2)] = [publication, row]
        self.assertEqual(self.case.kinds(), [])
        row["created_at"] = fx.ago(minutes=40)
        self.assertEqual(self.case.kinds(), ["review"])
        self.gh.comment_map[(fx.CONTROL, 2)] = [publication, row, row, row]
        self.assertEqual(self.case.kinds(), ["stuck"])
        self.assertNotIn("work", self.case.kinds())

    def test_only_starts_after_first_receipt_spend_reconciled_retry_budget(self):
        self.case.append()
        old = [fx.review_started("app", 12, fx.SHA, at=fx.ago(minutes=10)) for _ in range(3)]
        self.gh.comment_map[(fx.CONTROL, 3)].extend(old)
        self.assertEqual(self.case.kinds(), ["review"])
        latest = copy.deepcopy(self.gh.comment_map[(fx.CONTROL, 90)][-1])
        latest["created_at"] = fx.ago(seconds=1)
        self.gh.comment_map[(fx.CONTROL, 90)].append(latest)
        self.gh.comment_map[(fx.CONTROL, 3)].extend(
            fx.review_started("app", 12, fx.SHA, at=fx.ago(seconds=30)) for _ in range(3))
        self.assertEqual(self.case.kinds(), ["stuck"])
        self.assertNotIn("work", self.case.kinds())

    def test_unknown_original_epoch_is_not_replaced_by_a_later_label_or_review(self):
        with self.assertRaisesRegex(effectivescope.ScopeError, "authenticated original attempt epoch"):
            scopeanchor.Target.parse({**asdict(self.case.target), "epoch": "0"})
        self.assertEqual(self.gh.log, [])
