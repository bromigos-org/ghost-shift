"""The author's receipt held to its own session (agentlib/claims.py):
the record of checks and edits each harness's lines give, the
claims a receipt makes, and how each is judged."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import claims, transcript, verdict


def claude(*steps):
    """Claude Code's stream-json messages: ("bash", command, ok), ("edit", path)."""
    out = []
    for n, step in enumerate(steps):
        if step[0] == "bash":
            out.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"x{n}", "name": "Bash", "input": {"command": step[1]}}]}})
            out.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"x{n}", "is_error": not step[2],
                                                                 "content": "done" if step[2] else "Exit code 1"}]}})
        elif step[0] == "edit":
            out.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"x{n}", "name": "Edit",
                                                                      "input": {"file_path": step[1], "old_string": "a", "new_string": "b"}}]}})
        elif step[0] == "tool":
            out.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"x{n}", "name": step[1], "input": {}}]}})
            out.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"x{n}", "content": "ok"}]}})
    return out


def record_of(messages, workdir="/work/repo") -> str:
    lines, record = transcript.Lines(workdir), claims.Record()
    for message in messages:
        for line in lines.of(message):
            record.add(line)
    return record.text()


class TheRecord(unittest.TestCase):
    def test_claude_checks_and_edits(self):
        self.assertEqual(record_of(claude(("bash", "npm test", False), ("edit", "/work/repo/src/a.ts"), ("bash", "npm test && npm run lint", True))),
                         "teTL")

    def test_one_command_may_run_several_checks(self):
        self.assertEqual(record_of(claude(("bash", "cargo build && cargo test && cargo clippy", True))), "TBL", "in a fixed order: one command")

    def test_edits_outside_the_checkout_are_not_code(self):
        self.assertEqual(record_of(claude(("bash", "pytest -q", True), ("edit", "/tmp/agent-out/receipt.json"))), "T")

    def test_repeated_edits_are_one_letter(self):
        self.assertEqual(record_of(claude(("edit", "/work/repo/a"), ("edit", "/work/repo/b"))), "e")

    def test_a_browser_tool(self):
        self.assertEqual(record_of(claude(("tool", "mcp__playwright__browser_navigate"))), "W")

    def test_a_check_that_never_finished_counts_as_failed(self):
        message = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "k", "name": "Bash", "input": {"command": "pytest"}}]}}
        self.assertEqual(record_of([message]), "t")

    def test_codex_exit_codes(self):
        events = [{"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "go test ./..."}},
                  {"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "aggregated_output": "FAIL", "exit_code": 1}},
                  {"type": "item.completed", "item": {"id": "f", "type": "file_change", "changes": [{"path": "main.go", "kind": "update"}]}},
                  {"type": "item.completed", "item": {"id": "c2", "type": "command_execution", "command": "go test ./...", "aggregated_output": "ok", "exit_code": 0}}]
        self.assertEqual(record_of(events), "teT")

    def test_opencode_errors(self):
        events = [{"type": "tool_use", "part": {"tool": "bash", "callID": "o1", "state": {"status": "error", "input": {"command": "npx vitest run"}, "error": "1 failed"}}}]
        self.assertEqual(record_of(events), "t")

    def test_read_back_strictly(self):
        self.assertEqual(claims.checked("TeT"), "TeT")
        for bad in (None, 3, "TxT", "T" * (claims.MAX_EVENTS + 1)):
            self.assertIsNone(claims.checked(bad))

    def test_the_tee_feeds_both(self):
        got = []
        sender = type("S", (), {"add": lambda self, line: got.append(line)})()
        tee = claims.Tee(claims.Record(), sender)
        tee.add({"kind": "run", "ref": "t1", "text": "pytest"})
        self.assertEqual((tee.record.text(), len(got)), ("t", 1))


class TheClaims(unittest.TestCase):
    def test_what_a_receipt_claims(self):
        found = claims.claims_of({"delivered": "Adds the column. All tests pass; the build succeeds.", "why": "Lint is clean. Checked it in the browser."})
        self.assertEqual([c["kind"] for c in found], ["test", "build", "lint", "browser"])
        self.assertEqual(found[0]["line"], "All tests pass;")

    def test_negations_and_what_was_not_verified_claim_nothing(self):
        self.assertEqual(claims.claims_of({"delivered": "The tests did not pass on my machine. I couldn't check it in the browser.",
                                           "not_verified": [{"what": "tests pass", "why": "no database"}]}), [])

    def test_judged(self):
        found = [{"kind": k, "line": k} for k in ("test", "build", "lint", "browser")]
        statuses = {c["kind"]: c["status"] for c in claims.judge(found, "TbeL")}
        self.assertEqual(statuses, {"test": "stale", "build": "false", "lint": "supported", "browser": "missing"})

    def test_no_record_judges_nothing(self):
        self.assertEqual(claims.judge([{"kind": "test", "line": "x"}], None), [])


class TheGate(unittest.TestCase):
    def test_an_approval_does_not_stand_on_a_false_claim(self):
        held = work.hold_false_claims({"verdict": "approve", "risk": "low", "reasons": ["Fine."]}, [{"kind": "test"}])
        self.assertEqual((held["verdict"], held["by"], held["risk"]), ("request_changes", verdict.CLAIM_RULE, "medium"))
        self.assertTrue(held["reasons"][0].startswith("[new] The receipt says the tests passed"))
        self.assertEqual(held["reasons"][1], "Fine.")

    def test_anything_else_is_left_alone(self):
        asked = {"verdict": "request_changes", "risk": "medium", "reasons": ["x"]}
        self.assertIs(work.hold_false_claims(asked, [{"kind": "test"}]), asked)
        fine = {"verdict": "approve", "risk": "low", "reasons": []}
        self.assertIs(work.hold_false_claims(fine, []), fine)

    def test_the_ledger_says_how(self):
        line = verdict.render_ledger_comment({"verdict": "request_changes", "risk": "medium", "reasons": ["x"], "error": "", "by": verdict.CLAIM_RULE},
                                             "app", 7, "a" * 40, "gate")
        self.assertIn("by=claim_rule", line)
        self.assertIn("the receipt says a check passed that failed", line)


if __name__ == "__main__":
    unittest.main()
