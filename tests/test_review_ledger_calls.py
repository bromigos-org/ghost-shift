"""What a pull request's review reads of the ledgers (review.py `fetch` and `report`; 2026-12-22: 519 to 610 calls a review, 470 to
513 of them pages of ledger comments, each question reading the Reviews ledger whole again).

  * With the store's copy, neither step pages a ledger whole, and each says and writes what it does without it (`Calls`).
  * The copy only says which lines to read: one that is not on GitHub, or not as the copy has it, decides nothing (`Githubs`).
  * `report` takes the file only with the hash its job announced; without it, GitHub as before.

No network: GitHub is a fake that counts its calls as GitHub does, a page a hundred comments."""

import collections
import hashlib
import json
import os
import unittest
from unittest import mock

import fake_github as fx
import review
import test_review_and_schedule as review_cases
from agentlib import effectivescope, ledgerread, ledgerstore, markers, runtime
from agentlib.github import ACTIONS_BOT, GitHubError
from fake_github import CONTROL, NOW, SHA, FakeGitHub
from test_effective_scope import decision

REVIEWS, UNSTICK, IN_RUN = 91, 90, 334
MONTH = NOW.strftime("%Y-%m")
TASK = markers.task_hash("Lookup", "Original integration")
CONTRACT = "Done means: the lookup finds an exact path."


class Counted(FakeGitHub):
    """The control repository: each call counted by its kind, and whether any read a ledger issue whole."""

    def __init__(self):
        super().__init__()
        self.spent, self.whole, self.by_id = collections.Counter(), [], []

    def comments(self, owner, name, number, since=None):
        found = super().comments(owner, name, number, since=since)
        self.spent["pages"] += max(1, -(-len(found) // 100))
        if since is None:
            self.whole.append(number)
        return [dict(c) for c in found]

    def get(self, path, **query):
        head, _, cid = path.rpartition("/")
        if not head.endswith("/issues/comments"):
            return super().get(path, **query)
        self.spent["by id"] += 1
        self.by_id.append(int(cid))
        for lines in self.comment_map.values():
            for line in lines:
                if line["id"] == int(cid):
                    return dict(line)
        raise GitHubError(404, "GET", path, "Not Found")

    def issues(self, *args, **kwargs):
        self.spent["lists"] += 1
        return super().issues(*args, **kwargs)

    def labelled_issues_graphql(self, *args, **kwargs):
        self.spent["lists"] += 1
        return super().labelled_issues_graphql(*args, **kwargs)

    def issue_history(self, *args, **kwargs):
        self.spent["histories"] += 1
        return super().issue_history(*args, **kwargs)


class Reviewed(review_cases.Base):
    """A narrowed ticket's published pull request, with its lines among the thousands of others."""
    module = review

    def setUp(self):
        super().setUp()
        self.addCleanup(ledgerread.forget)
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 7), title="Lookup", body="Closes #7")
        self.gh.items["app"] = [dict(fx.issue(7, title="Lookup"), body="Original integration")]
        self.gh.diffs[("app", SHA)] = "diff --git a/p.py b/p.py\n+x\n"
        fx.register(123, "tick.yml", created="2026-11-27T18:55:00Z", updated="2026-11-27T18:59:00Z")
        fx.register(IN_RUN, "work.yml", "work app#7 new a1", created=fx.ago(minutes=50), status="in_progress")
        ruling = decision(at="2026-11-27T18:58:00Z", task_hash=TASK)
        self.control = self.tokens["CONTROL_TOKEN"] = Counted()
        self.control.add_repo(CONTROL)
        self.control.state_issue("Unstick", UNSTICK, [ruling])
        scope = effectivescope.resolve(self.control, fx.cfg(), {"repo": "app", "issue": 7, "epoch": fx.EPOCH, "task_hash": TASK})
        self.scope = scope.digest
        passed = markers.review_marker("approve", "low", SHA, repo="app", issue=7, base=fx.TIP, run=IN_RUN, round_=1, model="gpt-6.3-astra",
                                       inputs=markers.REVIEW_INPUTS_VERSION)
        others = [fx.ledger("app", 1000 + n, f"{n:040x}", "approve", "low", at=fx.ago(minutes=60), run=IN_RUN) for n in range(3000)]
        mine = [fx.contract("app", 7, TASK, CONTRACT, at=fx.ago(minutes=45), run=IN_RUN),
                fx.comment(f"{passed}\napp, issue #7, commit {SHA[:12]}: Approved (engine gate)\n- [pass] Design judge: the renders match.", user=ACTIONS_BOT, at=fx.ago(minutes=40)),
                fx.comment(effectivescope.publication_marker({"repo": "app", "issue": 7, "epoch": fx.EPOCH, "task_hash": TASK}, scope, SHA, IN_RUN), user=ACTIONS_BOT, at=fx.ago(minutes=35))]
        self.control.state_issue("Reviews", REVIEWS, others + mine)
        for number, first in ((UNSTICK, 1), (REVIEWS, 100)):
            for n, line in enumerate(self.control.comment_map[(CONTROL, number)]):
                line.update(id=first + n, issue_url=f"https://api.github.com/repos/acme/control/issues/{number}", updated_at=line["created_at"])
        self.contract, self.approval, self.binding = mine
        self.ruling = ruling
        self.control.spent.clear()
        self.control.whole.clear()

    def copy(self) -> str:
        """The store's copy of both ledgers as they are now, as this run's `ledgers` job leaves it; its hash."""
        parts = {}
        for name, title, number in (("reviews", "Reviews", REVIEWS), ("unstick", "Unstick", UNSTICK)):
            months = ledgerstore.months_back(NOW, ledgerstore.months_of(name))
            lines = ledgerstore.mirror_lines(self.control.comment_map[(CONTROL, number)], {number: f"{title} {MONTH}"})
            parts[name] = {"schema": 1, "ledger": name, "months": months, "fetched_at": markers.iso(NOW), "lines": [dict(line, seq=n + 1) for n, line in enumerate(lines)],
                           "complete": {"at": fx.ago(minutes=5), "watermark": max(line["comment_id"] for line in lines), "months": months, "refused": []}}
        self.path = os.path.join(self.tmp.name, "ledgers.json")
        raw = json.dumps({"schema": 2, "run": 5, "job": "ledgers", "ledgers": parts}).encode()
        with open(self.path, "wb") as handle:
            handle.write(raw)
        return hashlib.sha256(raw).hexdigest()

    def step(self, name, file="", sha256=""):
        self.control.spent.clear()
        self.control.whole.clear()
        self.control.by_id.clear()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=SHA, IN_ACCOUNT="0", IN_EPOCH=fx.EPOCH, IN_AUTHOR_FAMILY="gpt", IN_TASK_HASH=TASK, CONTROL_TOKEN="t",
                 LEDGERS_FILE=file, LEDGERS_SHA256=sha256, SCOPE_DIGEST=self.scope, REVIEW_TASK_HASH=TASK)
        with mock.patch.object(review, "GitHub", lambda *a, **k: self.control), mock.patch.object(review.prompts, "new_tag", return_value="t" * 32):
            self.assertEqual(review.main([name]), 0)
        self.assertEqual((ledgerread._MEMO, runtime.STORE_LEDGERS), (None, None), "forgotten with the step")

    def fetched(self, file=""):
        self.step("fetch", file)
        return self.get("agent-review", "prompt.md"), json.loads(self.get("agent-review", "meta.json")), self.outputs["scope_digest"]

    def reported(self, file="", sha256=""):
        changed = json.loads(self.get("agent-review", "meta.json"))["changed"]
        self.put("agent-review", "engine.json", {"status": "ok", "engine": "gate"})
        self.put("agent-review", "answer.txt", fx.answer("approve", "low", ["The change satisfies the narrowed task."], reviewed=changed))
        self.control.log.clear()
        self.step("report", file, sha256)
        return self.control.did("comment")

    def lines(self, number):
        return self.control.comment_map[(CONTROL, number)]


class Calls(Reviewed):
    def test_a_fetch_pages_no_ledger_whole_and_says_the_same(self):
        without = self.fetched()
        self.assertEqual(sorted(self.control.whole), [UNSTICK, REVIEWS], "GitHub alone: each ledger whole, once a step")
        self.assertLessEqual(self.control.spent["pages"], 45, "31 pages of Reviews, one of Unstick, and what changed since")
        self.copy()
        found = self.fetched(self.path)
        self.assertEqual(found, without)
        self.assertIn(CONTRACT, found[0])
        self.assertEqual((found[1]["carried"]["run"], found[2]), (IN_RUN, self.scope))
        self.assertEqual(self.control.whole, [])
        self.assertEqual(set(self.control.by_id), {line["id"] for line in (self.contract, self.approval, self.binding, self.ruling)}, "each line it rests on, and no other")
        self.assertLessEqual(sum(self.control.spent.values()), 40, dict(self.control.spent))

    def test_a_report_pages_no_ledger_whole_and_writes_the_same(self):
        self.fetched()
        without = self.reported()
        self.assertEqual(sorted(self.control.whole), [UNSTICK, REVIEWS])
        wrote = self.reported(sha256=self.copy(), file=self.path)
        self.assertEqual((wrote, len(wrote)), (without, 1))
        self.assertEqual(self.control.whole, [])
        self.assertEqual(set(self.control.by_id), {line["id"] for line in (self.contract, self.approval, self.binding, self.ruling)},
                         "every line of the ticket's: the scope asks by the ticket")
        self.assertLessEqual(sum(self.control.spent.values()), 25, dict(self.control.spent))

    def test_a_report_takes_no_file_without_the_hash_its_job_announced(self):
        self.fetched()
        without = self.reported()
        self.copy()
        for wrong in ("", "0" * 64):
            with self.subTest(sha256=wrong):
                self.assertEqual(self.reported(self.path, wrong), without)
                self.assertEqual(sorted(self.control.whole), [UNSTICK, REVIEWS], "GitHub, as without a file")

    def test_the_gate_s_steps_take_no_ledger(self):
        with mock.patch.object(ledgerread, "remember", side_effect=AssertionError("no ledger there")):
            for name in ("handover", "gate", "claude"):
                with mock.patch.dict(review.COMMANDS, {name: lambda: 0}):
                    self.assertEqual(review.main([name]), 0)


class Githubs(Reviewed):
    def test_a_line_the_copy_alone_has_decides_nothing(self):
        self.copy()
        reviews = self.lines(REVIEWS)
        for line in (self.contract, self.approval):
            reviews.remove(line)
        prompt, meta, _scope = self.fetched(self.path)
        self.assertNotIn(CONTRACT, prompt)
        self.assertNotIn("carried", meta)
        reviews.remove(self.binding)
        with self.assertRaises(effectivescope.ScopeError):
            self.fetched(self.path)

    def test_a_ruling_the_copy_alone_has_is_no_scope(self):
        self.copy()
        self.fetched(self.path)
        self.lines(UNSTICK).remove(self.ruling)
        with self.assertRaises(effectivescope.ScopeError):
            self.fetched(self.path)

    def test_a_line_changed_since_the_copy_is_read_as_github_has_it(self):
        self.copy()
        self.contract["body"] = self.contract["body"].replace("exact path", "exact name")
        self.approval["body"] = self.approval["body"].replace("verdict=approve", "verdict=request_changes")
        prompt, meta, _scope = self.fetched(self.path)
        self.assertIn("exact name", prompt)
        self.assertNotIn("carried", meta)

    def test_a_verdict_after_the_copy_is_seen(self):
        self.copy()
        later = dict(self.approval, id=9000, body=self.approval["body"].replace("verdict=approve", "verdict=request_changes"), created_at=fx.ago(minutes=2), updated_at=fx.ago(minutes=2))
        self.lines(REVIEWS).append(later)
        self.assertNotIn("carried", self.fetched(self.path)[1])

    def test_the_design_judge_s_pass_and_the_first_reader_are_githubs(self):
        self.copy()
        with mock.patch.object(runtime, "run_id", return_value=5):
            ledgerread.remember(self.path, 5)
        self.assertEqual(review.judged_at(self.control, fx.cfg(), "app", 7, SHA)["run"], IN_RUN)
        self.assertEqual(review.first_reader(self.control, fx.cfg(), "app", 7, SHA), "gpt-6.3-astra")
        self.lines(REVIEWS).remove(self.approval)
        self.assertIsNone(review.judged_at(self.control, fx.cfg(), "app", 7, SHA))
        self.assertEqual(review.first_reader(self.control, fx.cfg(), "app", 7, SHA), "")


if __name__ == "__main__":
    unittest.main()
