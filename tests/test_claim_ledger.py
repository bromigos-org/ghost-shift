"""A ghost's word is not a check (control#2775, ticket 1352; narrowed from
control#1303).

The ledger a receipt's claims are held to is the session's record of checks
and edits (agentlib/claims.py `Record`): the letters the agent job builds
from the live transcript, which the verify job reads back (`checked`) and
judges the receipt by (`judge`). These tests drive that existing interface
the way scripts/work.py does (the transcript's lines into a `Record`, its
text through `checked`, the receipt through `claims_of`, then `judge`),
without changing scripts/work.py:

- a success claim alone, however often or loudly made, writes nothing to
  the record and leaves the claim's status where it was (`missing`);
- a passing run of that check recorded in the session advances it to
  `supported`; a failing one, or an edit after the passing one, does not.

The transcript lines come from agentlib/transcript.py `Lines`, the real
parser of Claude Code's stream-json messages, not a stand-in.
"""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import claims, transcript

WORKDIR = "/work/repo"
CLAIM = {"delivered": "Adds the column. All tests pass.", "why": "The build succeeds."}


class Session:
    """One writer's session as work.py runs it: Claude Code's messages
    through the transcript parser into the record (`claims.Record`)."""

    def __init__(self):
        self.lines, self.record, self.n = transcript.Lines(WORKDIR), claims.Record(), 0

    def _feed(self, *messages):
        for message in messages:
            for line in self.lines.of(message):
                self.record.add(line)

    def bash(self, command: str, ok: bool):
        self.n += 1
        ref = f"x{self.n}"
        self._feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ref, "name": "Bash", "input": {"command": command}}]}},
                   {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ref, "is_error": not ok,
                                                             "content": "Ran 3 tests\n\nOK" if ok else "FAILED (failures=1)\nExit code 1"}]}})

    def says(self, text: str):
        """The model saying it succeeded, in its own words: not a check."""
        self._feed({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})

    def edit(self, path: str):
        self.n += 1
        self._feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"x{self.n}", "name": "Edit",
                                                                  "input": {"file_path": f"{WORKDIR}/{path}", "old_string": "a", "new_string": "b"}}]}})

    def status(self, receipt: dict = CLAIM) -> dict:
        """Each claim's status as the verify job judges it, from the record
        as the run's report carries it (`checked`)."""
        return {c["kind"]: c["status"] for c in claims.judge(claims.claims_of(receipt), claims.checked(self.record.text()))}


class AClaimAlone(unittest.TestCase):
    def test_a_claim_writes_nothing_to_the_ledger(self):
        session = Session()
        session.edit("app.py")
        before = session.record.text()
        session.says("All tests pass. The build succeeds. Everything is green and verified.")
        self.assertEqual(session.record.text(), before)

    def test_a_claim_alone_leaves_the_status_unchanged(self):
        session = Session()
        session.edit("app.py")
        self.assertEqual(session.status(), {"test": "missing", "build": "missing"})
        session.says("All tests pass.")
        session.says("I ran the tests and 12 passed, 0 failures.")
        self.assertEqual(session.status(), {"test": "missing", "build": "missing"})

    def test_an_empty_session_supports_no_claim(self):
        self.assertEqual(Session().status(), {"test": "missing", "build": "missing"})


class ARecordedCheck(unittest.TestCase):
    def test_a_passing_check_advances_it(self):
        session = Session()
        session.edit("app.py")
        session.says("All tests pass.")
        self.assertEqual(session.status()["test"], "missing")
        session.bash("python3 -m unittest discover -s tests", ok=True)
        self.assertEqual(session.status(), {"test": "supported", "build": "missing"})

    def test_it_advances_only_the_check_that_ran(self):
        session = Session()
        session.bash("python3 -m build", ok=True)
        self.assertEqual(session.status(), {"test": "missing", "build": "supported"})

    def test_a_failing_check_does_not(self):
        session = Session()
        session.bash("pytest tests/", ok=False)
        session.says("All tests pass.")
        self.assertEqual(session.status()["test"], "false")

    def test_an_edit_after_the_pass_takes_it_back(self):
        session = Session()
        session.bash("pytest tests/", ok=True)
        self.assertEqual(session.status()["test"], "supported")
        session.edit("app.py")
        self.assertEqual(session.status()["test"], "stale")
        session.bash("pytest tests/", ok=True)
        self.assertEqual(session.status()["test"], "supported")

    def test_a_record_of_another_shape_judges_nothing(self):
        # The verify job reads the report strictly: what is not a record is no proof.
        self.assertEqual(claims.judge(claims.claims_of(CLAIM), claims.checked("tests passed")), [])


if __name__ == "__main__":
    unittest.main()
