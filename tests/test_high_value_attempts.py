"""High-value tickets: two or three first attempts across Claude and GPT,
the best picked by tests and rubric (ticket 994, control#5432;
agentlib/highvalue.py, scripts/process_tickets.py).

    python3 -m unittest discover -s tests -p test_high_value_attempts.py
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

from agentlib import decidinglabels, highvalue  # noqa: E402
import process_tickets  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "high_value_tickets.json")


def attempt(id_, diff, lines=40, **more):
    base = {"id": id_, "diff": diff, "changed_lines": lines, "paths": ["scripts/x.py"], "regressions": 0,
            "tests": "pass", "contract_passed": 2, "contract_total": 2, "review": "approve"}
    base.update(more)
    return base


class Eligible(unittest.TestCase):
    def test_needs_the_label_and_a_check(self):
        self.assertTrue(highvalue.eligible({"labels": ["tier:high-value"], "body": "Check: `make test`"})[0])
        self.assertTrue(highvalue.eligible({"labels": [{"name": "Tier:High-Value"}], "body": "x\ncheck: python3 -m unittest\npass: exit 0"})[0])

    def test_no_label_or_no_check_is_one_attempt_as_before(self):
        self.assertEqual(highvalue.eligible({"labels": ["important"], "body": "Check: `make test`"}),
                         (False, "not labelled tier:high-value"))
        taken, why = highvalue.eligible({"labels": ["tier:high-value"], "body": "make it nicer; check it looks good"})
        self.assertFalse(taken)
        self.assertIn("no executable acceptance test", why)

    def test_a_bare_high_value_label_is_not_taken(self):
        # The old name is no label that decides anything, so on the lab forge anyone could make it.
        self.assertFalse(highvalue.eligible({"labels": ["high-value"], "body": "Check: `make test`"})[0])

    def test_the_label_is_one_the_engine_counts_as_deciding(self):
        # On the lab forge only the organisation's label of a deciding name counts (agentlib/decidinglabels.py).
        self.assertTrue(decidinglabels.decides(highvalue.LABEL))


class Plan(unittest.TestCase):
    def test_two_attempts_by_default_one_claude_one_codex(self):
        attempts, waits = highvalue.plan({"claude": 2, "gpt": 1})
        self.assertEqual(waits, "")
        self.assertEqual([(a["family"], a["provider"]) for a in attempts], [("claude", "claude"), ("gpt", "codex")])

    def test_explicit_empty_room_waits_rather_than_taking_default_slots(self):
        attempts, waits = highvalue.plan({})
        self.assertEqual(attempts, [])
        self.assertIn("no room on Claude and GPT", waits)

    def test_three_attempts_alternate_claude_and_codex(self):
        attempts, waits = highvalue.plan({"claude": 2, "gpt": 1}, wanted=3)
        self.assertEqual(waits, "")
        self.assertEqual([(a["family"], a["harness"]) for a in attempts],
                         [("claude", "Claude Code"), ("gpt", "Codex"), ("claude", "Claude Code")])

    def test_two_when_room_allows_only_two(self):
        attempts, _ = highvalue.plan({"claude": 1, "gpt": 1})
        self.assertEqual([a["family"] for a in attempts], ["claude", "gpt"])

    def test_third_goes_to_the_family_with_room(self):
        attempts, _ = highvalue.plan({"claude": 1, "gpt": 5}, wanted=3)
        self.assertEqual([a["family"] for a in attempts], ["claude", "gpt", "gpt"])

    def test_never_all_on_one_family(self):
        attempts, waits = highvalue.plan({"claude": 3, "gpt": 0})
        self.assertEqual(attempts, [])
        self.assertIn("no room on GPT", waits)

    def test_between_two_and_three(self):
        self.assertEqual(len(highvalue.plan({"claude": 9, "gpt": 9}, wanted=7)[0]), 3)
        self.assertEqual(len(highvalue.plan({"claude": 9, "gpt": 9}, wanted=1)[0]), 2)


class Prune(unittest.TestCase):
    def test_regressions_empty_and_unfinished_are_dropped(self):
        survivors, dropped = highvalue.prune([
            attempt("a1", "d1"),
            attempt("a2", "d2", regressions=2, tests="fail"),
            attempt("a3", "", lines=0),
            attempt("a4", "d4", finished=False),
        ])
        self.assertEqual([a["id"] for a in survivors], ["a1"])
        reasons = {a["id"]: why for a, why in dropped}
        self.assertIn("regression", reasons["a2"])
        self.assertEqual(reasons["a3"], "made no change")
        self.assertEqual(reasons["a4"], "did not finish")

    def test_duplicates_keep_the_best_graded(self):
        survivors, dropped = highvalue.prune([attempt("a1", "d1", review="none"), attempt("a2", "d1", review="approve")])
        self.assertEqual([a["id"] for a in survivors], ["a2"])
        self.assertEqual(dropped[0][1], "duplicate of a2 (the same change)")


class Rubric(unittest.TestCase):
    def test_rows_come_from_the_checks(self):
        grades = highvalue.grade([attempt("a1", "d1", contract_passed=1, contract_total=2, review="reject",
                                          protected_changed=True, paths=["docs/x.md"])], paths=["scripts/"])
        rows = {name: points for name, points, _w, _what in grades["a1"]["rows"]}
        self.assertEqual(rows, {"contract": 2.0, "review": 0.0, "scope": 0.0, "protected": 0.0, "size": 1.0})
        self.assertEqual(grades["a1"]["total"], 3.0)

    def test_clear_winner_is_chosen(self):
        picked = highvalue.select([attempt("a1", "d1"), attempt("a2", "d2", contract_passed=1)])
        self.assertEqual(picked["chosen"]["id"], "a1")
        self.assertEqual(picked["escalate"], "")

    def test_close_grades_with_different_changes_escalate(self):
        picked = highvalue.select([attempt("a1", "d1", 40), attempt("a2", "d2", 42)])
        self.assertIsNone(picked["chosen"])
        self.assertIn("attempts disagree", picked["escalate"])

    def test_no_survivor_escalates(self):
        self.assertEqual(highvalue.select([])["escalate"], "no attempt survived pruning")


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = process_tickets.main(list(argv))
        return code, out.getvalue()

    def test_logs_attempts_and_the_pick(self):
        code, out = self.run_cli("--high-value", "--tickets", FIXTURE)
        self.assertEqual(code, 0)
        self.assertIn("control#101: labelled tier:high-value, with an executable acceptance test: attempts=3 providers=claude,codex,claude: "
                      "a1 claude (Claude Code), a2 gpt (Codex), a3 claude (Claude Code)", out)
        self.assertIn("control#102: labelled tier:high-value, with an executable acceptance test: attempts=2 providers=claude,codex: "
                      "a1 claude (Claude Code), a2 gpt (Codex)", out)
        self.assertIn("pruned a2 gpt: regression: 3 repository test(s) failed", out)
        self.assertIn("pruned a3 claude: duplicate of a1 (the same change)", out)
        self.assertIn("control#101: chosen: a1 claude (Claude Code), chosen by tests and rubric", out)
        self.assertIn("control#102: escalate: attempts disagree", out)
        self.assertIn("control#103: skipped: no executable acceptance test", out)
        self.assertIn("control#104: skipped: not labelled tier:high-value", out)
        self.assertTrue(out.startswith("dry run: the tick does not dispatch parallel attempts yet"))

    def run_on(self, tickets):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(tickets, handle)
        try:
            code, out = self.run_cli("--high-value", "--tickets", handle.name, "--json")
        finally:
            os.unlink(handle.name)
        self.assertEqual(code, 0)
        return out, json.loads(out[out.index("\n["):])

    def ticket(self, attempts, room=None):
        return {"repo": "agents", "issue": 7, "labels": ["tier:high-value"], "body": "Check: `make test`",
                "room": {"claude": 1, "gpt": 1} if room is None else room, "attempts": attempts}

    def test_every_plan_in_the_fixture_spans_both_families(self):
        _code, out = self.run_cli("--high-value", "--tickets", FIXTURE)
        plans = [line for line in out.splitlines() if " attempts=" in line]
        self.assertEqual(len(plans), 2)
        for line in plans:
            listed = line.split(": ", 3)[3].split(", ")
            self.assertIn(len(listed), (2, 3))
            self.assertTrue(any(a.endswith("(Claude Code)") for a in listed), line)
            self.assertTrue(any(a.endswith("(Codex)") for a in listed), line)

    def test_the_pick_follows_the_tests_not_the_order(self):
        # Claude's attempt comes first but breaks the repository's tests: Codex's must win.
        out, results = self.run_on([self.ticket([attempt("a1", "d1", regressions=1, tests="fail"), attempt("a2", "d2")])])
        self.assertEqual(results[0]["chosen"], "a2")
        self.assertIn("chosen: a2 gpt (Codex), chosen by tests and rubric", out)

    def test_a_clearly_better_review_wins_over_order(self):
        out, results = self.run_on([self.ticket([attempt("a1", "d1", review="reject"), attempt("a2", "d2")])])
        self.assertEqual(results[0]["chosen"], "a2")
        self.assertEqual(results[0]["escalate"], "")

    def test_nothing_surviving_escalates_and_picks_nothing(self):
        out, results = self.run_on([self.ticket([attempt("a1", "d1", tests="fail"), attempt("a2", "", lines=0)])])
        self.assertIsNone(results[0]["chosen"])
        self.assertEqual(results[0]["escalate"], "no attempt survived pruning")
        self.assertNotIn("chosen by tests and rubric", out)

    def test_one_family_alone_waits_rather_than_taking_every_attempt(self):
        out, results = self.run_on([self.ticket([attempt("a1", "d1")], room={"claude": 3, "gpt": 0})])
        self.assertEqual(results[0]["attempts"], [])
        self.assertIsNone(results[0]["chosen"])
        self.assertIn("waits: no room on GPT", out)

    @staticmethod
    def plan_line(out):
        """(count, providers, [(id, family, harness)]) from the bare command's plan line."""
        import re
        lines = [line for line in out.splitlines() if line.startswith("high-value plan: ")]
        assert len(lines) == 1, out
        m = re.fullmatch(r"high-value plan: attempts=(\d+) providers=([a-z,]+): (.+)", lines[0])
        assert m, lines[0]
        listed = [re.fullmatch(r"(a\d+) (\w+) \((.+)\)", part).groups() for part in m.group(3).split(", ")]
        return int(m.group(1)), m.group(2).split(","), listed

    def test_bare_plan_splits_its_attempts_across_both_families(self):
        # The narrowed Done when runs `python process_tickets.py --high-value`; what
        # it must show is a plan split across Claude Code and Codex. A planner that
        # put both attempts on one family, or a line whose parts disagree, fails here.
        code, out = self.run_cli("--high-value")
        self.assertEqual(code, 0)
        count, providers, listed = self.plan_line(out)
        self.assertEqual(count, len(listed))
        self.assertEqual(len(providers), len(listed))
        self.assertEqual([i for i, _f, _h in listed], [f"a{n}" for n in range(1, count + 1)])
        families = [f for _i, f, _h in listed]
        self.assertEqual(sorted(set(families)), ["claude", "gpt"], out)
        self.assertEqual(families[0], "claude", "Claude goes first")
        # What the issue asks, written here and not read from the code: Claude's
        # attempts run in Claude Code and GPT's in Codex, listed as "claude" and
        # "codex". A mapping that swapped or renamed either fails here.
        issue_says = {"claude": ("claude", "Claude Code"), "gpt": ("codex", "Codex")}
        for provider, (_id, family, harness) in zip(providers, listed):
            self.assertEqual((provider, harness), issue_says[family], out)

    def test_bare_plan_is_the_planners_not_a_canned_line(self):
        # Change what the planner knows and the printed line must change with it:
        # a CLI that printed a fixed "attempts=2 providers=claude,codex" fails here.
        old_provider, old_default = highvalue.PROVIDER, highvalue.DEFAULT_ATTEMPTS
        try:
            highvalue.PROVIDER = {"claude": "claude-x", "gpt": "codex-x"}
            _code, out = self.run_cli("--high-value")
            self.assertIn("providers=claude-x,codex-x", out)
            self.assertNotIn("providers=claude,codex", out)
            highvalue.PROVIDER = old_provider
            highvalue.DEFAULT_ATTEMPTS = 3
            _code, out = self.run_cli("--high-value")
            count, providers, _listed = self.plan_line(out)
            self.assertEqual((count, providers), (3, ["claude", "codex", "claude"]))
        finally:
            highvalue.PROVIDER, highvalue.DEFAULT_ATTEMPTS = old_provider, old_default

    def test_bare_plan_comes_from_the_planner_and_its_room(self):
        # With no free Codex slot the bare command must wait, not print a plan
        # that puts both attempts on Claude.
        old = highvalue.DEFAULT_ROOM
        try:
            highvalue.DEFAULT_ROOM = {"claude": 3, "gpt": 0}
            code, out = self.run_cli("--high-value")
            self.assertEqual(code, 0)
            self.assertIn("high-value plan: waits: no room on GPT", out)
            self.assertNotIn("attempts=", out)
            # One slot each: three asked for, only two can be planned.
            highvalue.DEFAULT_ROOM = {"claude": 1, "gpt": 1}
            _code, out = self.run_cli("--high-value", "--attempts", "3")
            count, providers, _listed = self.plan_line(out)
            self.assertEqual((count, providers), (2, ["claude", "codex"]))
        finally:
            highvalue.DEFAULT_ROOM = old

    def test_bare_high_value_as_a_command(self):
        # Run as the Done when runs it, a script from scripts/: its imports must
        # resolve there, and the plan it prints must be the planner's.
        import subprocess
        script = os.path.join(HERE, "..", "scripts", "process_tickets.py")
        done = subprocess.run([sys.executable, "process_tickets.py", "--high-value"], cwd=os.path.dirname(script),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        count, providers, listed = self.plan_line(done.stdout)
        attempts, _waits = highvalue.plan(None, highvalue.DEFAULT_ATTEMPTS)
        self.assertEqual(count, len(attempts))
        self.assertEqual(providers, [a["provider"] for a in attempts])
        self.assertEqual(listed, [(a["id"], a["family"], a["harness"]) for a in attempts])

    def test_three_attempts_on_request(self):
        code, out = self.run_cli("--high-value", "--attempts", "3")
        self.assertEqual(code, 0)
        self.assertIn("attempts=3 providers=claude,codex,claude", out)

    def test_nothing_is_chosen_until_every_planned_attempt_reported(self):
        # Claude's attempt is in and would win alone; Codex's has not reported yet.
        out, results = self.run_on([self.ticket([attempt("a1", "d1")])])
        self.assertIsNone(results[0]["chosen"])
        self.assertEqual(results[0]["escalate"], "")
        self.assertIn("waiting for a2 gpt", out)
        self.assertNotIn("rubric a1", out)
        self.assertNotIn("chosen by tests and rubric", out)

    def test_explicit_empty_room_in_a_ticket_waits(self):
        out, results = self.run_on([self.ticket([attempt("a1", "d1"), attempt("a2", "d2")], room={})])
        self.assertEqual(results[0]["attempts"], [])
        self.assertIn("waits: no room on Claude and GPT", out)

    def test_json_results(self):
        code, out = self.run_cli("--high-value", "--tickets", FIXTURE, "--json")
        self.assertEqual(code, 0)
        results = json.loads(out[out.index("\n["):])
        self.assertEqual([r["chosen"] for r in results], ["a1", None, None, None])

    def test_bad_input_is_refused(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{}")
        try:
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                process_tickets.main(["--tickets", handle.name])
            err = io.StringIO()
            with redirect_stdout(io.StringIO()):
                old, sys.stderr = sys.stderr, err
                try:
                    code = process_tickets.main(["--high-value", "--tickets", handle.name])
                finally:
                    sys.stderr = old
            self.assertEqual(code, 2)
            self.assertIn("expected a JSON list", err.getvalue())
        finally:
            os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
