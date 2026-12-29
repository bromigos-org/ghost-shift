"""Every dispatch a run makes of itself keeps who writes it and where it runs
(2026-12-02: sandbox-work#4's lab attempt went to its fix round without
`family: lab`, and the round ran as Claude Code on an account at its limit).

The run's own next runs, its hand-over to another account and its next fix
round, are built from one list of work.yml's inputs (work.WORK_INPUTS), held
here to the workflow's own list, so an input added later is carried unless it
is named as one the next run changes. The families come from one list too
(markers.FAMILIES), so a family added later is carried by every dispatch and
read back by every reader, or by none."""

from __future__ import annotations

import inspect
import os
import re
import unittest
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import markers

import act
import work

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def workflow_inputs() -> list:
    """work.yml's `workflow_dispatch` inputs, by name, read with the standard
    library as tests/test_workflows.py reads the workflows: every company's
    test runner has Python and nothing else (no PyYAML in the sandbox's lane,
    2026-12-02). An input is a key at six spaces under `    inputs:` of
    `  workflow_dispatch:`, up to the next line indented less."""
    with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
        text = handle.read()
    block = re.search(r"(?m)^  workflow_dispatch:\n    inputs:\n((?:(?:      .*)?\n)+)", text)
    if block is None:
        raise AssertionError("work.yml has no workflow_dispatch inputs block")
    return re.findall(r"(?m)^      ([A-Za-z_][A-Za-z0-9_]*):\s*(?:#.*)?$", block.group(1))


def a_run(**over) -> dict:
    """A run's inputs as work.py `setup` reads them: every input set to a value of its own."""
    inputs = {"repo": "app", "issue": 7, "mode": "new", "pr": "", "attempt": 2, "reason": "resume", "runner": "acme-lab", "account": 1, "tries": 1,
              "timeout_minutes": 90, "review_runner": "acme-lab", "epoch": "20261202T002857Z", "task_hash": "a" * 32, "session_anchor": "github:1#7",
              "google_accounts": "admin", "create_acts": 2, "round": 2, "prior": "1.2.3.4.5.6", "family": "lab", "arch": "any", "sandbox": "large",
              "shell": "acme-shell-arm", "model": "hive", "effort": "high"}
    inputs.update(over)
    return inputs


class OneList(unittest.TestCase):
    """A lab run that reports a limit (never handed to a Claude account) and
    the work run's gate told the lab wrote it are tested through the real
    finish and gate jobs in tests/test_act_and_work.py (Stages)."""

    def test_the_list_is_the_workflows(self):
        self.assertEqual(sorted(work.WORK_INPUTS), sorted(name for name in workflow_inputs() if name != "nonce"),
                         "an input added to work.yml is added to work.WORK_INPUTS, and so carried by every hand-over and fix round")
        self.assertLessEqual(set(work.HANDOVER_CHANGES), set(work.WORK_INPUTS))

    def test_a_hand_over_keeps_every_input_but_those_it_changes(self):
        run = a_run()
        handed = work.handover_inputs(run, 2)
        for key in work.WORK_INPUTS:
            if key in ("account", "tries"):
                continue
            with self.subTest(key=key):
                self.assertEqual(handed.get(key), run.get(key), f"{key} is carried")
        self.assertEqual((handed["account"], handed["tries"]), (2, 2))

    def test_each_family_survives_and_claude_is_written_as_nothing(self):
        for family in markers.OTHER_WRITERS:
            with self.subTest(family=family):
                self.assertEqual(work.handover_inputs(a_run(family=family), 2)["family"], family)
        self.assertNotIn("family", work.handover_inputs(a_run(family="claude"), 2))
        self.assertEqual(markers.FAMILIES[0], "claude")

    def dispatches(self, family: str):
        """The fix round's and the hand-over's inputs, and the lines they
        write, from the real start_round and next_account (the ledgers and
        the clock stood in for)."""
        from fake_github import FakeGitHub
        written = []

        class Control(FakeGitHub):
            def comment(self, owner, name, number, body):
                written.append(body)
                return super().comment(owner, name, number, body)

        run = a_run(family=family, round=1, prior="", reason="", account=1)
        env = {"AGENT_OUT_ID": "5011", "HANDOFF_SHA256": "b" * 64, "VERIFIED_HEAD": "c" * 40, "BASE_SHA": "d" * 40}
        with mock.patch.object(work, "reviews_used", lambda *a: (0, 6)), mock.patch.object(work, "ran_seconds", lambda *a: 60), \
             mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: []), \
             mock.patch.object(work.runtime, "state_issue", lambda *a, **k: {"number": 1}), \
             mock.patch.object(work.runtime, "run_id", lambda: 501):
            cfg = fake_github.cfg()
            round_inputs, why = work.start_round(cfg, Control(), run, lambda name, default="": env.get(name, default), {}, fake_github.NOW)
            handed = work.next_account(cfg, Control(), run, 3, fake_github.NOW)
        return round_inputs, why, handed, written

    def test_the_fix_round_and_the_hand_over_keep_the_family_and_say_it(self):
        for family in markers.OTHER_WRITERS:
            with self.subTest(family=family):
                round_inputs, why, handed, written = self.dispatches(family)
                self.assertEqual(why, "")
                self.assertEqual((round_inputs["family"], round_inputs["sandbox"], round_inputs["arch"]), (family, "large", "any"))
                # The round is no input of its own (25 is GitHub's most): it follows from `prior` (work.py `round_of`).
                self.assertNotIn("round", round_inputs)
                self.assertEqual(work.round_of("", round_inputs["prior"]), 2)
                self.assertEqual((handed[1]["family"], handed[1]["sandbox"], handed[1]["arch"]), (family, "large", "any"))
                round_line, handover_line = written
                self.assertIn(f" family={family} ", round_line.split("\n")[0])
                self.assertIn("kind=handover", handover_line)
                self.assertIn(f" family={family} ", handover_line.split("\n")[0], "the hand-over line names the family")
        round_inputs, _why, handed, _written = self.dispatches("claude")
        self.assertNotIn("family", round_inputs)
        self.assertNotIn("family", handed[1])

    def test_the_lines_say_the_family(self):
        for kind in ("start", "handover", "round"):
            with self.subTest(kind=kind):
                line = markers.run_marker(kind, "app", 7, "20261202T002857Z", "new", 2, run=5, family="lab", **({"round_": 2} if kind == "round" else {}))
                self.assertIn("family=lab", line)
                (entry,) = markers.run_entries([fake_github.comment(line, user=fake_github.ACTIONS_BOT)], fake_github.ACTIONS_BOT)
                self.assertEqual(entry["family"], "lab")

    def test_every_dispatch_takes_the_family_from_the_one_list(self):
        for module in (act, work):
            source = inspect.getsource(module)
            self.assertNotIn('in ("gpt", "lab")', source, module.__name__)
            self.assertNotIn('in ("claude", "gpt", "lab")', source, module.__name__)
        self.assertIn('"family": a.get("family") if a.get("family") in markers.OTHER_WRITERS else "",', inspect.getsource(act))


if __name__ == "__main__":
    unittest.main()
