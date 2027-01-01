"""What a review on the lab's forge decides by, from the session store alone (review_chain.py `_ledgers`, review.py): the contract and
the gate's approval, one of them a line from when the ledger was still on GitHub. Its client refuses every call to GitHub, so whatever
asked for one would fail here. Only the store's answer is a stand-in."""

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
import review
import review_chain as chainreview
from agentlib import ledgerread, markers, runtime
from agentlib.github import GitHubError, NoGitHub
from fake_github import SHA, TIP
from test_ledger_revokes import DUAL, KEY, STORE, part
from test_ledger_sources import NOW, copy, direct

TASK, CONTRACT, RUN = "d" * 32, "Done means: the lookup finds an exact path.", 334
CONTRACT_LINE = markers.contract_marker("original", "app", 7, TASK, RUN) + "\n" + CONTRACT
APPROVAL_LINE = (markers.review_marker("approve", "low", SHA, repo="app", issue=7, base=TIP, run=RUN, round_=1, model="big-model", inputs=markers.REVIEW_INPUTS_VERSION)
                 + f"\napp, issue #7, commit {SHA[:12]}: Approved (engine gate)")
OLD, NEW = 2000, 60          # minutes ago: before the ledger went both ways and then to the store alone, and after


class FromTheStore(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"RUNNER_TEMP": folder, "GITHUB_RUN_ID": "61", "AGENT_RUN_PLACE": "forge", "CONTROL_TOKEN": ""}))
        self.enterContext(mock.patch.object(runtime, "now", return_value=NOW))
        self.addCleanup(ledgerread.forget)
        self.cfg = fx.cfg()
        object.__setattr__(self.cfg, "ledger_sources", {"reviews": "store"})
        self.gh = runtime.github_from_env("CONTROL_TOKEN")
        self.assertIsInstance(self.gh, NoGitHub)

    def given(self, *lines, **said):
        """The step's own read of its ledgers, with this Reviews ledger as the store's answer."""
        def answer(argv):
            os.makedirs(os.path.dirname(argv[1]), exist_ok=True)
            with open(argv[1], "w", encoding="utf-8") as handle:
                json.dump({"schema": 2, "run": 61, "job": os.environ["GITHUB_JOB"], "control": "control", "ledgers": {"reviews": part(list(lines), 7, **{"sources": STORE, **said})}}, handle)
            return 0
        with mock.patch.object(chainreview.ledgers_fetch, "main", answer):
            chainreview._ledgers()

    def contract(self):
        return review.stored_contract(self.gh, self.cfg, "app", 7, TASK, by_id=True)[0]

    def approval(self):
        return review.in_run_approval(self.gh, self.cfg, "app", 7, SHA, TIP)

    def test_a_line_of_github_s_time_and_one_of_the_store_s_are_both_found(self):
        for old, new in ((CONTRACT_LINE, APPROVAL_LINE), (APPROVAL_LINE, CONTRACT_LINE)):
            with self.subTest(old=old[:30]):
                self.given(copy(7, OLD, old), direct(KEY, 1, NEW, new))
                self.assertEqual((self.contract(), self.approval()), (CONTRACT, {"run": RUN, "model": "big-model"}))

    def test_one_taken_back_decides_nothing(self):
        lines = copy(7, OLD, CONTRACT_LINE), direct(KEY, 1, NEW, APPROVAL_LINE)
        self.given(*lines, revokes=["gh-7"])
        self.assertEqual((self.contract(), self.approval()["run"]), ("", RUN))
        self.given(*lines, revokes=[KEY])
        self.assertEqual((self.contract(), self.approval()), (CONTRACT, None))

    def test_one_that_was_in_both_when_the_engine_moved_is_read_from_the_last_copy(self):
        self.given(copy(7, 50, CONTRACT_LINE), copy(6, 40, APPROVAL_LINE), sources=DUAL)
        self.assertEqual((self.contract(), self.approval()), (CONTRACT, {"run": RUN, "model": "big-model"}))

    def test_a_ledger_still_written_on_github_is_an_error_and_never_an_empty_one(self):
        self.given(copy(7, 50, CONTRACT_LINE), copy(6, 40, APPROVAL_LINE), sources=(("github", 0),))
        with self.assertRaises(GitHubError):
            self.contract()
        self.assertIsNone(self.approval(), "the gate reviews again")


if __name__ == "__main__":
    unittest.main()
