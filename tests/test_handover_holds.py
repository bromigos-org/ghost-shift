"""A limited run's hand-over skips the accounts the account broker holds
(ticket 1224; docs/accounts.md, "Held for every business that shares it").

The finish job has no identity token, so it reads the broker's `GET /healthz`
`held` (broker/broker.py), as it already reads `started_at` there. An
unreadable or older answer leaves the choice as it was.

    python3 -m unittest tests.test_handover_holds
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import unittest
import urllib.error
from datetime import timedelta
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)
from fake_github import FakeGitHub

from agentlib import markers

import work

NOW = fake_github.NOW
BROKER = "http://agent-broker.agent-broker.svc.cluster.local:8080"


def a_run(**over) -> dict:
    inputs = {"repo": "app", "issue": 7, "mode": "new", "pr": "", "attempt": 1, "reason": "", "runner": "acme-lab", "account": 1, "tries": 1,
              "timeout_minutes": 90, "review_runner": "acme-lab", "epoch": "20261202T002857Z", "task_hash": "a" * 32, "session_anchor": ""}
    inputs.update(over)
    return inputs


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Holds(unittest.TestCase):
    def setUp(self):
        self.cfg = dataclasses.replace(fake_github.cfg(), accounts_source="broker")
        self.repo = f"{self.cfg.org}/{self.cfg.control_repo}"
        self.asked = []

    def health(self, held):
        return {"status": "ok", "started_at": markers.iso(NOW - timedelta(hours=2)), "previous_stop": "shutdown", "held": held}

    def until(self, hours=3):
        return markers.iso(NOW + timedelta(hours=hours))


class HandOverSkipsHolds(Holds):
    def hand_over(self, answer, count=4, account=1, cfg=None):
        """The real next_account, with the ledgers empty and /healthz
        answering `answer` (a dict, an exception, or bytes)."""
        def urlopen(url, timeout=None):
            self.asked.append(url)
            if isinstance(answer, Exception):
                raise answer
            return Answer(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": BROKER, "GITHUB_RUN_ID": "501"}), \
             mock.patch.object(work.urllib.request, "urlopen", urlopen), \
             mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: []), \
             mock.patch.object(work.runtime, "state_issue", lambda *a, **k: {"number": 1}):
            handed = work.next_account(cfg or self.cfg, FakeGitHub(), a_run(account=account), count, NOW)
        return handed[0] if handed else None

    def test_a_hand_over_never_picks_an_account_the_broker_holds(self):
        # Account 2 is next in turn; the broker holds it (another business hit its limit).
        self.assertEqual(self.hand_over(self.health({self.repo: [{"account": 2, "until": self.until()}]})), 3)
        self.assertEqual(self.asked, [f"{BROKER}/healthz"])
        # Every other account held: no hand-over at all, rather than one that fails at its ticket step.
        held = [{"account": n, "until": self.until()} for n in (2, 3, 4)]
        self.assertIsNone(self.hand_over(self.health({self.repo: held})))

    def test_only_this_business_s_live_holds_count(self):
        # Another business's holds on its own numbering, and a hold that has ended, change nothing.
        other = {"other-org/agents": [{"account": 2, "until": self.until()}]}
        self.assertEqual(self.hand_over(self.health(other)), 2)
        self.assertEqual(self.hand_over(self.health({self.repo: [{"account": 2, "until": self.until(-1)}]})), 2)

    def test_an_unreadable_holds_list_leaves_the_choice_as_today(self):
        for label, answer in (("broker down", urllib.error.URLError("refused")), ("timeout", OSError("timed out")),
                              ("not JSON", b"<html>"), ("an older broker", {"status": "ok"}),
                              ("held not a map", self.health([2])), ("rows not a list", self.health({self.repo: "2"})),
                              ("bad rows", self.health({self.repo: [{"account": "2", "until": self.until()}, {"account": 2}, {"account": True, "until": self.until()},
                                                                    {"account": 2, "until": "soon"}]}))):
            with self.subTest(label):
                self.assertEqual(self.hand_over(answer), 2)

    def test_no_broker_is_not_asked(self):
        self.assertEqual(self.hand_over(self.health({self.repo: [{"account": 2, "until": self.until()}]}),
                                        cfg=dataclasses.replace(self.cfg, accounts_source="github-secrets")), 2)
        self.assertEqual(self.asked, [])


class FixRoundsAndRefusedStarts(Holds):
    """2026-12-22: the broker held account 3 from 16:53 to 17:47 UTC, and nine
    fix rounds were still started on it."""

    def asked_of(self, held, call, jobs=None):
        answer = self.health({self.repo: [{"account": n, "until": self.until()} for n in held]})
        control = mock.Mock(run_jobs=lambda *a: jobs or [])
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": BROKER, "GITHUB_RUN_ID": "501", "AGENT_ACCOUNT_COUNT": "3"}), \
             mock.patch.object(work.urllib.request, "urlopen", lambda url, timeout=None: Answer(json.dumps(answer).encode())), \
             mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: []):
            return call(control)

    def test_a_fix_round_takes_a_free_account_when_its_own_is_held(self):
        for held, own, want in (((), 3, 3), ((1, 2), 3, 3), ((3,), 3, 1), ((3, 1), 3, 2), ((1,), 1, 2), ((1, 2, 3), 3, 3), ((4,), 4, 1)):
            with self.subTest(held=held, own=own):
                self.assertEqual(self.asked_of(held, lambda control: work.round_account(self.cfg, control, a_run(account=own), NOW)), want)

    def test_a_fix_round_returns_to_an_account_that_answered_after_its_refused_sign_in(self):
        at, lines = NOW - timedelta(minutes=20), []

        def of(control):
            with mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: lines):
                return work.round_account(self.cfg, control, a_run(account=3), NOW)

        lines.append(fake_github.comment(markers.account_line(3, at, "review app#4", 77, until=at + timedelta(hours=1)) + "\n"
                                + markers.signed_out_line(3, at, "review app#4", 77), user=fake_github.ACTIONS_BOT, at=markers.iso(at)))
        self.assertEqual(self.asked_of((), of), 1)
        lines.append(fake_github.usage(3, 0.2, run=78, when=markers.iso(NOW - timedelta(minutes=5))))
        self.assertEqual(self.asked_of((), of), 3)

    def test_a_round_keeps_the_try_count_and_says_it_moved(self):
        written = []
        env = {"AGENT_OUT_ID": "5011", "HANDOFF_SHA256": "b" * 64, "VERIFIED_HEAD": "c" * 40, "BASE_SHA": "d" * 40}
        run = dict(a_run(account=3), round=1, prior="")

        def start(control):
            with mock.patch.object(work, "review_counts", lambda *a, **k: (0, 6, 0, True)), mock.patch.object(work, "ran_seconds", lambda *a: 60), \
                 mock.patch.object(work.ledgerwrite, "append", lambda gh, cfg, base, line: written.append(line)):
                return work.start_round(self.cfg, control, run, lambda name, default="": env.get(name, default), {}, NOW)

        moved, why = self.asked_of((3,), start)
        self.assertEqual((moved["account"], moved["tries"], why), (1, 1, ""))
        (line,) = markers.run_entries([fake_github.comment(written[0], user=fake_github.ACTIONS_BOT)], fake_github.ACTIONS_BOT)
        self.assertEqual((line["kind"], line["account"]), ("round", 1), "the line names the account the run is started on")
        self.assertIn("account 3 is at its limit, so it goes on on account 1", written[0])
        stayed, _ = self.asked_of((), start)
        self.assertEqual(stayed["account"], 3)
        self.assertNotIn("at its limit", written[1])

    def test_a_run_was_refused_only_when_its_account_is_held_and_it_failed_at_the_ticket(self):
        ticket = [{"name": "Ticket (author)", "conclusion": "failure"}, {"name": "Agent", "conclusion": "skipped"}]
        steps = lambda *names: [{"name": "Ticket (author)", "conclusion": "success"},  # noqa: E731
                                {"name": "Agent", "conclusion": "failure", "steps": [{"name": "Set up job", "conclusion": "success"}]
                                 + [{"name": name, "conclusion": "failure"} for name in names]}]
        for held, jobs, want in (((3,), ticket, True), ((3,), steps(work.EXCHANGE_STEP), True), ((2,), ticket, False), ((), ticket, False),
                                 ((3,), steps("Run the agent"), False), ((3,), steps("Run the agent", work.EXCHANGE_STEP), False), ((3,), steps(), False),
                                 ((3,), [], False), ((3,), ["odd", {"name": "Agent", "steps": None}], False)):
            with self.subTest(held=held, jobs=jobs):
                self.assertIs(self.asked_of(held, lambda control: work.account_refused(control, self.cfg, a_run(account=3), NOW), jobs), want)

    def test_the_step_the_refusal_is_known_by_is_the_workflows(self):
        with open(os.path.join(os.path.dirname(work.__file__), os.pardir, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        agent = text[text.index("\n  agent:\n"):]
        self.assertIn(f"- name: {work.EXCHANGE_STEP}\n", agent)
        self.assertLess(agent.index(work.EXCHANGE_STEP), agent.index("scripts/work.py\" run\n"), "before any model")
        self.assertIn("\n    name: Ticket (author)\n", text)


if __name__ == "__main__":
    unittest.main()
