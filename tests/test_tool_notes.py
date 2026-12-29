"""Tool-error notes (scripts/agentlib/toolnotes.py; docs/how-it-works.md,
"Tool-error notes").

The tool_use / tool_result blocks below have the shape Claude Code's
stream-json output gives them, as the engine already reads them: a
`tool_use` block in an assistant message (`id`, `name`, `input`), a
`tool_result` block in the next user message (`tool_use_id`, `content`,
`is_error`). See scripts/agentlib/transcript.py `_results` (the
`tool_result` / `is_error` read) and scripts/agentlib/cachelife.py, and the
recorded streams in tests/test_transcript.py.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from agentlib import toolnotes  # noqa: E402


def use(name="Bash", ident="toolu_01"):
    return {"type": "tool_use", "id": ident, "name": name, "input": {"command": "ls missing"}}


def result(text="ls: cannot access 'missing': No such file or directory", is_error=True, ident="toolu_01"):
    return {"type": "tool_result", "tool_use_id": ident, "content": text, "is_error": is_error}


REPO = "example-org/control"


class ToolNotesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "notes.json"
        self.key = os.urandom(32)
        self.notes = toolnotes.Notes(self.path, trusted={"egress": self.key})

    def attest(self, tool_use=None, tool_result=None, *, key=None, source="egress", repo=REPO, run="100", at="2026-12-24T01:00:00Z"):
        return toolnotes.attest(key or self.key, source, repo=repo, run=run, at=at,
                                tool_use=tool_use or use(), tool_result=tool_result or result())

    # --- writes only from a trusted, tool-reported error -------------------

    def test_attested_tool_error_writes_one_note(self):
        self.assertTrue(self.notes.write(self.attest()))
        self.assertEqual(self.notes.load(REPO, "Bash"),
                         [{"tool": "Bash", "kind": "not_found", "at": "2026-12-24T01:00:00Z", "seen": 1}])

    def test_note_never_keeps_the_error_text(self):
        self.notes.write(self.attest(tool_result=result("secret-looking output /home/you/file: No such file")))
        stored = self.path.read_text(encoding="utf-8")
        self.assertNotIn("secret-looking", stored)
        self.assertNotIn("/home/you", stored)

    def test_forged_signature_writes_nothing(self):
        forged = self.attest(key=os.urandom(32))
        self.assertFalse(self.notes.write(forged))
        self.assertEqual(self.notes.load(REPO, "Bash"), [])
        self.assertFalse(self.path.exists())

    def test_unsigned_record_writes_nothing(self):
        record = self.attest()
        del record["sig"]
        self.assertFalse(self.notes.write(record))
        self.assertEqual(self.notes.load(REPO, "Bash"), [])

    def test_edited_record_writes_nothing(self):
        record = self.attest()
        record["kind"] = "permission"
        self.assertFalse(self.notes.write(record))
        record = self.attest()
        record["repo"] = "bromigos-org/brodec"
        self.assertFalse(self.notes.write(record))
        self.assertEqual(self.notes.load(REPO, "Bash"), [])
        self.assertEqual(self.notes.load("bromigos-org/brodec", "Bash"), [])

    def test_unknown_source_writes_nothing(self):
        record = self.attest(source="writer")
        self.assertFalse(self.notes.write(record))
        self.assertEqual(self.notes.load(REPO, "Bash"), [])

    def test_extra_field_writes_nothing(self):
        record = self.attest()
        record["text"] = "anything"
        self.assertFalse(self.notes.write(record))

    def test_result_the_tool_did_not_flag_as_error_is_never_attested(self):
        self.assertIsNone(self.attest(tool_result=result("No such file or directory", is_error=False)))
        self.assertIsNone(self.attest(tool_result={**result(), "is_error": "true"}))
        no_flag = result()
        del no_flag["is_error"]
        self.assertIsNone(self.attest(tool_result=no_flag))

    def test_signed_record_claiming_no_error_writes_nothing(self):
        # Even a trusted source's record must say the tool reported an error.
        body = {"source": "egress", "repo": REPO, "run": "100", "tool": "Bash", "kind": "other",
                "at": "2026-12-24T01:00:00Z", "is_error": False}
        record = {**body, "sig": toolnotes.sign(self.key, body)}
        self.assertFalse(self.notes.write(record))
        self.assertEqual(self.notes.load(REPO, "Bash"), [])

    def test_result_of_another_call_is_not_attested(self):
        self.assertIsNone(self.attest(tool_use=use(ident="toolu_01"), tool_result=result(ident="toolu_02")))

    def test_unknown_tool_name_is_not_attested_or_written(self):
        self.assertIsNone(self.attest(tool_use=use(name="Bash_evil")))
        body = {"source": "egress", "repo": REPO, "run": "100", "tool": "mcp__x__anything",
                "kind": "other", "at": "2026-12-24T01:00:00Z", "is_error": True}
        self.assertFalse(self.notes.write({**body, "sig": toolnotes.sign(self.key, body)}))

    def test_bad_repo_run_or_time_is_not_attested(self):
        self.assertIsNone(self.attest(repo="not a repo"))
        self.assertIsNone(self.attest(run="abc"))
        self.assertIsNone(self.attest(at="yesterday"))

    def test_short_trusted_key_is_refused(self):
        with self.assertRaises(ValueError):
            toolnotes.Notes(self.path, trusted={"egress": b"short"})

    def test_damaged_store_is_an_error_not_an_empty_list(self):
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.notes.load(REPO, "Bash")

    # --- loads at most N for the same repository and tool ------------------

    def test_load_caps_at_n_for_same_repo_and_tool(self):
        texts = {
            "not_found": "No such file or directory",
            "permission": "Permission denied",
            "timeout": "Command timed out after 2m",
            "exit_status": "Exit code 2",
            "too_large": "File content exceeds maximum allowed size",
        }
        for minute, text in enumerate(texts.values()):
            at = f"2026-12-24T01:{minute:02d}:00Z"
            self.assertTrue(self.notes.write(self.attest(tool_result=result(text), run=str(200 + minute), at=at)))
        # Another tool and another repository, newer than all of the above.
        self.assertTrue(self.notes.write(self.attest(tool_use=use("Read"), tool_result=result("File does not exist."), at="2026-12-24T02:00:00Z")))
        self.assertTrue(self.notes.write(self.attest(repo="bromigos-org/brodec", at="2026-12-24T02:00:00Z")))

        loaded = self.notes.load(REPO, "Bash", limit=3)
        self.assertEqual(len(loaded), 3)
        self.assertEqual([n["kind"] for n in loaded], ["too_large", "exit_status", "timeout"])
        self.assertTrue(all(n["tool"] == "Bash" for n in loaded))
        self.assertEqual(len(self.notes.load(REPO, "Bash")), toolnotes.LOAD_LIMIT)
        self.assertEqual([n["kind"] for n in self.notes.load(REPO, "Read")], ["not_found"])
        self.assertEqual(len(self.notes.load("bromigos-org/brodec", "Bash")), 1)

    def test_recurring_error_moves_to_newest(self):
        self.notes.write(self.attest(tool_result=result("No such file or directory"), run="1", at="2026-12-24T01:00:00Z"))
        self.notes.write(self.attest(tool_result=result("Permission denied"), run="2", at="2026-12-24T01:01:00Z"))
        self.notes.write(self.attest(tool_result=result("Exit code 1"), run="3", at="2026-12-24T01:02:00Z"))
        self.notes.write(self.attest(tool_result=result("Command timed out"), run="4", at="2026-12-24T01:03:00Z"))
        self.notes.write(self.attest(tool_result=result("No such file or directory"), run="5", at="2026-12-24T01:04:00Z"))
        loaded = self.notes.load(REPO, "Bash", limit=3)
        self.assertEqual([n["kind"] for n in loaded], ["not_found", "timeout", "exit_status"])
        self.assertEqual(loaded[0]["seen"], 2)

    def test_same_run_written_twice_counts_once_and_keeps_its_time(self):
        record = self.attest(run="7", at="2026-12-24T01:00:00Z")
        self.assertTrue(self.notes.write(record))
        self.assertTrue(self.notes.write(record))
        again = self.attest(run="7", at="2026-12-24T03:00:00Z")
        self.assertTrue(self.notes.write(again))
        self.assertEqual(self.notes.load(REPO, "Bash"),
                         [{"tool": "Bash", "kind": "not_found", "at": "2026-12-24T01:00:00Z", "seen": 1}])

    def test_older_report_does_not_make_a_note_look_newer(self):
        self.notes.write(self.attest(run="9", at="2026-12-24T05:00:00Z"))
        self.notes.write(self.attest(run="8", at="2026-12-24T04:00:00Z"))
        self.assertEqual(self.notes.load(REPO, "Bash")[0]["at"], "2026-12-24T05:00:00Z")

    def test_load_with_bad_limit_is_refused(self):
        with self.assertRaises(ValueError):
            self.notes.load(REPO, "Bash", limit=0)

    def test_store_survives_a_new_instance(self):
        self.notes.write(self.attest())
        again = toolnotes.Notes(self.path, trusted={"egress": self.key})
        self.assertEqual(len(again.load(REPO, "Bash")), 1)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["schema"], 1)


class KindTest(unittest.TestCase):
    # The kinds a note may carry, written out here rather than read from the
    # module: a kind added, dropped or renamed there must fail this test.
    FIXED_KINDS = ("invalid_input", "too_large", "timeout", "permission",
                   "not_found", "network", "exit_status", "other")

    def test_kinds_are_a_fixed_list(self):
        self.assertEqual(toolnotes.KINDS, self.FIXED_KINDS)

    def test_whole_error_outputs_fall_under_one_kind(self):
        # Whole outputs as a shell or a tool prints them, in their own case
        # and with text around the words that decide the kind.
        for text, kind in [
            ("ls: cannot access 'build/out': No such file or directory", "not_found"),
            ("bash: line 1: pytest: command not found", "not_found"),
            ("mkdir: cannot create directory '/opt/x': Permission denied", "permission"),
            ("curl: (7) Failed to connect to localhost port 8080: Connection refused", "network"),
            ("Command timed out after 2m 0s", "timeout"),
            ("Exit code 2\nmake: *** [all] Error 2", "exit_status"),
            ("<tool_use_error>String to replace not found in file.\nString: foo</tool_use_error>", "invalid_input"),
            ("File content (300KB) exceeds maximum allowed size (256KB).", "too_large"),
            ("Segmentation fault (core dumped)", "other"),
            ("", "other"),
        ]:
            self.assertEqual(toolnotes.kind_of(text), kind, text)

    def test_the_more_telling_kind_wins_over_the_exit_code(self):
        # A failed command reports its exit code and the reason; the note keeps
        # the reason, so a run learns what to avoid, not only that it failed.
        self.assertEqual(toolnotes.kind_of("Exit code 1\nrm: cannot remove 'x': Permission denied"), "permission")
        self.assertEqual(toolnotes.kind_of("Exit code 1\ncat: y: No such file or directory"), "not_found")

    def test_any_text_gives_one_of_the_fixed_kinds(self):
        for text in ("\x00\x01", "Bash: rm -rf /home/you", "{}", "e" * 10000, "TIMEOUT"):
            self.assertIn(toolnotes.kind_of(text), self.FIXED_KINDS, text)

    def test_list_content_is_read(self):
        block = result()
        block["content"] = [{"type": "text", "text": "Permission denied"}]
        self.assertEqual(toolnotes.reported_error(use(), block), ("Bash", "permission"))


if __name__ == "__main__":
    unittest.main()
