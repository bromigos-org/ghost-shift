"""control#6205: "22 tickets used up its starts" on 2026-12-17. The run history of two of the tickets it
cites, control#3153 and control#3317, as the Reviews ledger recorded it (tests/fixtures/start_wave_2026_12_15), names one
cause: the engine's own commit check refused their attempts with "the branch brings in commits that do not descend
from the commit the run started from". Each note's carried work had left main at more than one place (its `starts`),
and the run counted from a newer one than the oldest. The same refusal ended five attempts of control#3154, also cited,
that morning (Reviews ledger, runs 49491777640 to 49530497137).

Main fixed it in three steps (#3227 prepare, #3283 descent by any path, #3379 publish): the run counts from the oldest
place the work left main, only on main's own history. These tests hold the records to that cause, then rebuild their
shape in a real repository and run the engine's own prepare (`clone_target`) and publish (`check_bundle`) on it."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402
import work  # noqa: E402
from agentlib import handoffnote  # noqa: E402
import test_act_and_work as taw  # noqa: E402
from test_act_and_work import NEW, REAL_PATH, WorkBase, agent, commit, sh  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "start_wave_2026_12_15", "handoffs.json")
ELSEWHERE = "the branch brings in commits that do not descend from the commit the run started from"


def recorded() -> list[dict]:
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)["notes"]


class TheRecords(unittest.TestCase):
    """What the run history says, read by the engine's own parser and classifier."""

    def test_two_cited_tickets_stopped_on_the_same_refusal(self):
        from agentlib import ownstops  # only here: TheirShape also runs against the engine from before the fix
        rows = recorded()
        self.assertEqual({f"{row['repo']}#{row['issue']}" for row in rows}, {"control#3153", "control#3317"})
        for row in rows:
            with self.subTest(ticket=row["issue"]):
                note = handoffnote._valid(row["note"])
                self.assertIsNotNone(note, "the note as the finish job wrote it reads back")
                self.assertEqual(note["stop"], "checks")
                self.assertIn(ELSEWHERE, note["ended"])
                # The engine's own reading: a refusal no writer could have passed (agentlib/ownstops.py).
                self.assertEqual(ownstops.cause(note), "depth")

    def test_each_ones_work_left_main_at_more_than_one_place_and_the_run_counted_from_one_of_them(self):
        for row in recorded():
            with self.subTest(ticket=row["issue"]):
                note = handoffnote._valid(row["note"])
                self.assertGreater(len(note["starts"]), 1, "two lines of work: the cause the fix answers")
                self.assertIn(note["start"], note["starts"])

    def test_starts_lost_so_are_not_held_against_the_ticket(self):
        # planner.backoff_hold takes these off what a ticket used (ownstops.lost); the cap itself is untouched.
        from agentlib import ownstops
        notes = [handoffnote._valid(row["note"]) for row in recorded()]
        self.assertEqual(ownstops.lost(notes), 2)


class TheirShape(WorkBase):
    """The records' shape in a real repository: forge work with two lines, the note's `start` the newer of its
    `starts`, as #3317's was (59f91f77 of 59f91f77 and e41dcfa4)."""

    def setUp(self):
        super().setUp()
        self.remote()
        self.n = 0

    def fresh(self, **kwargs):
        area = os.path.join(self.tmp.name, "agent-area")
        if os.path.exists(area):
            self.n += 1
            os.rename(area, os.path.join(self.tmp.name, f"area{self.n}"))
        return self.clone(**kwargs)

    def check(self, dest, base, name):
        path = os.path.join(self.tmp.name, f"{name}.bundle")
        sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            return work.check_bundle(fx.cfg(), NEW, self.url, "", path, base, "main", os.path.join(self.tmp.name, f"pub-{name}"), "123")

    def two_lines(self):
        """(oldest, newer, the forge's bundle, its head, the line from `oldest`'s commit)."""
        dest, oldest, _ = self.fresh()
        first = agent(dest, "src/half.py")                     # line 1, from the older main
        line = os.path.join(self.tmp.name, "line.bundle")
        sh(dest, "bundle", "create", line, f"{oldest}..agent/issue-7")
        commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        dest2, newer, _ = self.fresh()                         # line 2, from main's newer tip
        self.assertNotEqual(newer, oldest)
        agent(dest2, "src/mine.py")
        sh(dest2, "fetch", "-q", line, "refs/heads/agent/issue-7:refs/workspace/forge", env=taw.BASE_ENV)
        sh(dest2, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/forge", env=taw.BASE_ENV)
        head = sh(dest2, "rev-parse", "HEAD")
        forge = os.path.join(self.tmp.name, "forge.bundle")
        sh(dest2, "bundle", "create", forge, f"{newer}..agent/issue-7")
        return oldest, newer, forge, head, first

    def note(self, head, start, starts):
        """The #3317 record with this repository's commits in it, read back as the next run reads it."""
        row = next(row for row in recorded() if row["issue"] == 3317)
        found = handoffnote._valid(dict(row["note"], forge="agent/issue-7", head=head, start=start, starts=starts))
        self.assertEqual(found["start"], start)
        return found

    def bring_in(self, dest, forge):
        sh(dest, "fetch", "-q", forge, "refs/heads/agent/issue-7:refs/workspace/forge", env=taw.BASE_ENV)
        sh(dest, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/forge", env=taw.BASE_ENV)

    def test_the_cause_counting_from_the_newer_start_leaves_a_line_outside(self):
        oldest, newer, _forge, head, first = self.two_lines()
        # What was refused: from the newer start, the older line's commit is not on any path to the head.
        dest = os.path.join(self.tmp.name, "agent-area", "repo")
        on_path = set(sh(dest, "rev-list", "--ancestry-path", f"{newer}..{head}").split())
        self.assertNotIn(first, on_path)
        self.assertIn(first, sh(dest, "rev-list", head, "--not", newer).split(), "yet it is the work's own commit")

    def test_the_next_attempt_counts_from_the_oldest_start_and_its_commits_pass(self):
        oldest, newer, forge, head, _first = self.two_lines()
        carry = self.note(head, newer, [oldest, newer])
        dest, base, _ = self.fresh(carry=carry)
        self.assertEqual(base, oldest, "prepare counts from the oldest place the work left main")
        self.bring_in(dest, forge)
        mine = agent(dest, "src/rest.py")
        result = self.check(dest, base, "after")
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(result["head"], mine)
        self.assertEqual(sorted(result["paths"]), ["src/half.py", "src/mine.py", "src/rest.py"])

    def test_an_attempt_from_mains_tip_that_brings_the_work_in_passes_too(self):
        # #3317 started from main's tip ("started_from": "default") and the agent's job brought the older work in.
        oldest, _newer, forge, _head, _first = self.two_lines()
        dest, base, _ = self.fresh()
        self.assertNotEqual(base, oldest)
        self.bring_in(dest, forge)
        mine = agent(dest, "src/rest.py")
        result = self.check(dest, base, "from-tip")
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual((result["head"], result["counted_from"]), (mine, oldest))

    def test_a_line_from_outside_mains_history_is_still_refused(self):
        oldest, newer, forge, head, _first = self.two_lines()
        dest, base, _ = self.fresh(carry=self.note(head, newer, [oldest, newer]))
        self.bring_in(dest, forge)
        # A line with no commit of main's under it, made as the agent (so only its history can refuse it).
        tree = sh(dest, "rev-parse", "HEAD^{tree}")
        outside = sh(dest, "commit-tree", tree, "-m", "a line from elsewhere", env=taw.BASE_ENV)
        sh(dest, "merge", "-q", "--no-ff", "--no-edit", "--allow-unrelated-histories", outside, env=taw.BASE_ENV)
        result = self.check(dest, base, "side")
        self.assertFalse(result["ok"])
        self.assertIn(ELSEWHERE, result["reason"])


if __name__ == "__main__":
    unittest.main()
