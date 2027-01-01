"""What the store must know of a run before another may read it (agentlib/readable.py)."""

import json
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import account_ticket  # noqa: E402
import fake_github as fx  # noqa: E402
from agentlib import config, readable  # noqa: E402
from agentlib.github import ForgeRun, GitHubError  # noqa: E402
from test_open_web import History, put  # noqa: E402


class Control:
    def __init__(self, **runs):
        self.runs = {int(k[1:]): v for k, v in runs.items()}

    def workflow_run(self, org, repo, run):
        found = self.runs.get(run)
        if isinstance(found, Exception):
            raise found
        return found


def said(*events, on=True, name="app", private=True, labels=(), opened=False, runs=(), control=None, number=4):
    cfg = types.SimpleNamespace(sessions_run_words=on, org="acme", control_repo="agents", label=lambda label: label)
    out = readable.said(cfg, control or Control(), History(*(events or (put("agent-ready"),))), {"name": name, "private": private}, {"labels": list(labels)}, number,
                        opened=opened, runs=None if runs is None else list(runs))
    return json.loads(out) if out else None


class Said(unittest.TestCase):
    def test_off_and_without_a_ticket_nothing_is_said(self):
        self.assertIsNone(said(on=False))
        self.assertIsNone(said(number=0))

    def test_a_clean_run_on_a_private_repository(self):
        self.assertEqual(said(), {"facts": {"author": True, "private": True, "open": True, "never_lab": True, "clear_of_judge": True}, "powers": [], "took_up": []})

    def test_each_no(self):
        self.assertFalse(said(private=False)["facts"]["private"])
        self.assertFalse(said(put("lab"), put("lab", "unlabeled"))["facts"]["never_lab"])
        self.assertEqual(said(labels=[{"name": "lab"}])["powers"], ["lab"])
        self.assertEqual(said(opened=True)["powers"], ["file"])
        self.assertFalse(said(opened=True, name="Agents")["facts"]["clear_of_judge"])

    def test_the_runs_it_takes_up_only_when_the_attempt_is_sure(self):
        control = Control(r5={"run_attempt": 1}, r6={"run_attempt": 2}, r7=GitHubError(503, "GET", "x", "away"), r8=ForgeRun(8, ".github/workflows/work.yml"))
        self.assertEqual(said(runs=[5], control=control)["took_up"], ["5.1"])
        self.assertEqual(said(runs=[8], control=control)["took_up"], ["8.1"], "the forge's runs have one attempt")
        for runs in ([6], [7], [9], [5, 6], None):
            self.assertIsNone(said(runs=runs, control=control)["took_up"], runs)

    def test_the_switch_is_off_until_a_companys_file_says_so(self):
        self.assertFalse(config.parse(fx.BUSINESS).sessions_run_words)
        self.assertTrue(config.parse(fx.BUSINESS + "sessions:\n  run_words: true\n").sessions_run_words)
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "sessions:\n  run_words: 1\n")

    def test_whose_work_it_starts_from(self):
        def of(prior=None, note=None, carried=False, **inputs):
            return readable.taken_up({"mode": "new", "attempt": 1, "reason": "", **inputs}, prior, note, carried=carried)
        self.assertEqual(of(), [])
        self.assertEqual(of(prior={"run": 5}, mode="fix"), [5])
        self.assertEqual(of(note={"run": 6}, carried=True, attempt=2), [6])
        for unknown in ({"mode": "fix"}, {"carried": True}, {"attempt": 2}, {"reason": "restart"}, {"note": {"goal": "x"}}):
            self.assertIsNone(of(**unknown), unknown)

    def test_the_ticket_job_sends_it_only_with_a_ticket(self):
        sent = []
        post = account_ticket.brokerclient.post
        account_ticket.brokerclient.post = lambda broker, path, token, body, **k: sent.append(body) or (200, {"ticket": "t" * 43, "expires_at": 1})
        try:
            for issue, words in ((4, {"x": 1}), (0, {"x": 1}), (4, None)):
                account_ticket.ask_ticket("http://b", "t", "author", repository="acme/app", issue=issue, words=words)
        finally:
            account_ticket.brokerclient.post = post
        self.assertEqual(["words" in body for body in sent], [True, False, False])


if __name__ == "__main__":
    unittest.main()
