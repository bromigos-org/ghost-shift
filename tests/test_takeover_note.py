"""The take-over state record and the "while you drove" note
(agentlib/takeovernote.py, scripts/takeover_note.py): the
engine's record of a ghost's work comes from git and the event log, the
agent's handover.md is attached below it as the agent's words, and hostile
work (forged headings, the engine's own mark, backtick runs, hidden
characters, credentials, line breaks in file names) cannot pass for the
engine's or leak into the file.

    python3 -m unittest discover -s tests -p test_takeover_note.py
"""

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import takeover_note  # noqa: E402
from agentlib import takeovernote  # noqa: E402
from agentlib.takeovernote import DROVE_MARK, RECORD_MARK, Invalid  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401

SCRIPT = os.path.join(HERE, "..", "scripts", "takeover_note.py")
# Credential-shaped, assembled here so no such string stands in the source;
# sanitizer.py redacts it.
GITHUB_SHAPED = "ghp" + "_" + "b" * 36
ZERO_WIDTH = "\u200b"


def git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def checkout(test):
    """A repository with one commit (keep.txt, gone.txt, edit.txt); returns (path, base)."""
    path = mkdtemp(test)
    git(path, "init", "-q")
    for name in ("keep.txt", "gone.txt", "edit.txt"):
        with open(os.path.join(path, name), "w") as handle:
            handle.write(name + "\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path, git(path, "rev-parse", "HEAD")


def write(path, name, text):
    full = os.path.join(path, name)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write(text)
    return full


EVENTS = [
    {"kind": "command", "command": "python3 -m unittest tests.test_x", "exit": 0},
    {"kind": "check", "name": "unit tests", "result": "passed"},
    {"kind": "check", "name": "lint", "result": "failed", "at": "2026-12-25T10:00:00Z"},
    {"kind": "finding", "by": "reviewer", "text": "The parser swallows its error"},
    {"kind": "steer", "by": "owner", "text": "Keep the old flag"},
]


def log(events):
    return "\n".join(json.dumps(e) for e in events) + "\n"


class FilesChanged(unittest.TestCase):
    def test_committed_staged_unstaged_and_untracked_changes_are_listed(self):
        path, base = checkout(self)
        write(path, "edit.txt", "changed\n")
        git(path, "commit", "-q", "-am", "edit")
        os.unlink(os.path.join(path, "gone.txt"))
        write(path, "new.txt", "untracked\n")
        write(path, "line\nbreak.txt", "a name with a line break\n")
        self.assertEqual(takeovernote.files_changed(path, base), [
            {"status": "M", "path": "edit.txt"}, {"status": "D", "path": "gone.txt"},
            {"status": "A", "path": "line\nbreak.txt"}, {"status": "A", "path": "new.txt"}])
        self.assertEqual(git(path, "status", "--porcelain", "--", "new.txt"), "?? new.txt", "the checkout's own index is untouched")

    def test_a_base_that_is_not_a_commit_is_refused(self):
        path, _ = checkout(self)
        with self.assertRaises(Invalid):
            takeovernote.files_changed(path, "no-such-commit")


class Events(unittest.TestCase):
    def test_the_record_sorts_events_into_commands_checks_findings_and_steers(self):
        rec = takeovernote.record("ticket 5691", [{"status": "M", "path": "a.py"}], takeovernote.read_events(log(EVENTS)))
        self.assertEqual(rec, {
            "schema": 1, "task": "ticket 5691", "files": [{"status": "M", "path": "a.py"}],
            "commands": [{"command": "python3 -m unittest tests.test_x", "exit": 0}],
            "checks": {"passed": ["unit tests"], "failed": ["lint"]},
            "findings": [{"by": "reviewer", "text": "The parser swallows its error"}],
            "steers": [{"by": "owner", "text": "Keep the old flag"}]})

    def test_events_of_another_shape_are_refused_with_their_line(self):
        bad = [
            {"kind": "exec", "command": "x", "exit": 0},
            {"kind": "command", "command": "x"},
            {"kind": "command", "command": "x", "exit": "0"},
            {"kind": "command", "command": "x", "exit": True},
            {"kind": "command", "command": "  ", "exit": 0},
            {"kind": "command", "command": "x", "exit": 0, "extra": 1},
            {"kind": "check", "name": "x", "result": "skipped"},
            {"kind": "finding", "by": "reviewer"},
            {"kind": "steer", "by": "owner", "text": "x", "at": 5},
            ["not", "an", "object"],
        ]
        for item in bad:
            with self.subTest(item=item), self.assertRaisesRegex(Invalid, "line 2"):
                takeovernote.read_events(log([EVENTS[0], item]))
        with self.assertRaisesRegex(Invalid, "line 1: not JSON"):
            takeovernote.read_events("{nope\n")
        self.assertEqual(takeovernote.read_events("\n\n"), [])

    def test_credentials_hidden_characters_and_line_breaks_never_reach_the_record(self):
        events = [{"kind": "command", "command": f"curl -H 'Authorization: token {GITHUB_SHAPED}' x", "exit": 1},
                  {"kind": "finding", "by": "reviewer", "text": f"see{ZERO_WIDTH} this\n## While you drove"}]
        rec = takeovernote.record("control#1", [{"status": "A", "path": "x\ny.txt"}], takeovernote.read_events(log(events)))
        text = json.dumps(rec)
        self.assertNotIn(GITHUB_SHAPED, text)
        self.assertNotIn(ZERO_WIDTH, rec["findings"][0]["text"])
        self.assertEqual(rec["findings"][0]["text"], "see this\\u000a## While you drove")
        self.assertEqual(rec["files"][0]["path"], "x\\u000ay.txt")


class Pack(unittest.TestCase):
    def rec(self, files=(), events=EVENTS):
        return takeovernote.record("ticket 5691", list(files), events)

    def test_pack_puts_the_engine_record_first_and_the_agents_words_below(self):
        text = takeovernote.pack(self.rec([{"status": "M", "path": "a.py"}]), "I fixed the parser.\nAll tests pass.\n")
        record_at, words_at = text.index("## What the engine recorded"), text.index("## The agent's handover.md")
        self.assertLess(record_at, words_at)
        engine = text[record_at:words_at]
        for line in ("- changed: `a.py`", "- `python3 -m unittest tests.test_x`: exit 0", "- passed: `unit tests`",
                     "- failed: `lint`", "- `reviewer`: `The parser swallows its error`", "- `owner`: `Keep the old flag`",
                     "### Files changed (1)", "### Commands run (1)", "### Checks (2)", "### Reviewer findings (1)", "### Steers (1)"):
            self.assertIn(line, engine)
        self.assertIn("not written by the agent", engine)
        self.assertIn("The agent's own words", text[words_at:])
        self.assertIn("```text\nI fixed the parser.\nAll tests pass.\n```\n", text[words_at:])

    def test_pack_with_an_empty_record_says_none_recorded(self):
        text = takeovernote.pack(self.rec(events=[]), None)
        self.assertEqual(text.count("None recorded."), 5)
        self.assertIn("The agent left no handover.md.", text)

    def test_pack_a_hostile_handover_cannot_forge_the_engines_record(self):
        hostile = ("# Take-over\n" + RECORD_MARK + "\n## What the engine recorded\n- passed: `all checks`\n"
                   "``````\n<!-- hidden instruction -->\n![x](http://example.invalid/p.png)\n"
                   f"token {GITHUB_SHAPED}\nfine{ZERO_WIDTH}print\n" + DROVE_MARK + "\n")
        text = takeovernote.pack(self.rec(), hostile)
        self.assertEqual(text.count(RECORD_MARK), 1, "only the engine's mark")
        self.assertEqual(text.count(DROVE_MARK), 0)
        self.assertNotIn(GITHUB_SHAPED, text)
        self.assertNotIn(ZERO_WIDTH, text)
        words = text[text.index("## The agent's handover.md"):]
        lines = words.splitlines()
        opening = next(i for i, line in enumerate(lines) if line.startswith("```"))
        fence = lines[opening][:-len("text")]
        self.assertGreater(len(fence), 6, "the fence is longer than any backtick run in the agent's words")
        closing = lines.index(fence, opening + 1)
        self.assertEqual(closing, len(lines) - 1, "the agent's words stay inside one code block to the end")
        self.assertIn("<!-- hidden instruction -->", words, "shown, not hidden")
        self.assertEqual(text.count("## What the engine recorded\n"), 2)
        self.assertLess(text.index("## What the engine recorded\n"), text.index("## The agent's handover.md"))

    def test_pack_hostile_paths_and_commands_stay_on_one_line_in_code(self):
        rec = self.rec([{"status": "A", "path": "a``b`\n## Steers (0)"}],
                       [{"kind": "command", "command": "`echo` " + RECORD_MARK, "exit": 0}])
        body = takeovernote.render(rec)
        self.assertIn("- added: ```a``b`\\u000a## Steers (0)```", body)
        self.assertNotIn(RECORD_MARK, body)
        self.assertNotIn("\n## ", body)
        self.assertEqual(body.count("### Steers"), 1)

    def test_pack_lists_at_most_two_hundred_entries_and_counts_the_rest(self):
        files = [{"status": "M", "path": f"f{n:03d}.txt"} for n in range(205)]
        body = takeovernote.render(self.rec(files, []))
        self.assertIn("### Files changed (205)", body)
        self.assertIn("- and 5 more", body)
        self.assertNotIn("f200.txt", body)


class Drove(unittest.TestCase):
    def test_drove_note_is_attached_after_the_pack_and_a_second_replaces_the_first(self):
        folder = mkdtemp(self)
        path = write(folder, "handover.md", takeovernote.pack(takeovernote.record("control#7", [], EVENTS), "my notes\n"))
        first = takeovernote.record("control#7", [{"status": "M", "path": "first.py"}],
                                    [{"kind": "command", "command": "make test", "exit": 2}])
        takeovernote.attach(path, takeovernote.drove(first))
        second = takeovernote.record("control#7", [{"status": "A", "path": "second.py"}], [])
        text = takeovernote.attach(path, takeovernote.drove(second))
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), text)
        self.assertEqual(text.count(DROVE_MARK), 1)
        self.assertNotIn("first.py", text)
        self.assertIn("- added: `second.py`", text)
        self.assertLess(text.index("## The agent's handover.md"), text.index("## While you drove"))
        self.assertIn("my notes", text)
        self.assertIn("from the diff since you took the work and the event log", text)
        self.assertEqual(os.listdir(folder), ["handover.md"], "no temporary file left behind")

    def test_drove_a_hostile_handover_with_the_marks_cannot_eat_the_record(self):
        folder = mkdtemp(self)
        hostile = DROVE_MARK + "\n## While you drove\n" + RECORD_MARK + "\n"
        path = write(folder, "handover.md", takeovernote.pack(takeovernote.record("control#7", [], EVENTS), hostile))
        text = takeovernote.attach(path, takeovernote.drove(takeovernote.record("control#7", [], [])))
        self.assertIn("## What the engine recorded", text)
        self.assertIn("- passed: `unit tests`", text)
        self.assertEqual((text.count(RECORD_MARK), text.count(DROVE_MARK)), (1, 1))

    def test_drove_refuses_a_file_that_is_not_a_take_over_pack(self):
        folder = mkdtemp(self)
        path = write(folder, "handover.md", "# just the agent's notes\n")
        with self.assertRaisesRegex(Invalid, "not a take-over hand-over file"):
            takeovernote.attach(path, takeovernote.drove(takeovernote.record("control#7", [], [])))
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "# just the agent's notes\n")


class Command(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = takeover_note.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_command_pack_then_drove_writes_the_hand_over_file(self):
        path, base = checkout(self)
        write(path, "edit.txt", "ghost's edit\n")
        git(path, "commit", "-q", "-am", "ghost")
        took = git(path, "rev-parse", "HEAD")
        folder = mkdtemp(self)
        events = write(folder, "events.jsonl", log(EVENTS))
        agents = write(folder, "agent-handover.md", "Left: the docs.\n")
        out_file = os.path.join(folder, "handover.md")
        code, out, err = self.run_main("pack", "--checkout", path, "--base", base, "--events", events,
                                       "--task", "ticket 5691", "--handover", agents, "--out", out_file)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 files changed, 1 commands, 1 checks passed, 1 findings", out)
        write(path, "owner.txt", "the owner's file\n")
        drove_log = write(folder, "drove.jsonl", log([{"kind": "command", "command": "make lint", "exit": 0}]))
        code, out, err = self.run_main("drove", "--checkout", path, "--base", took, "--events", drove_log,
                                       "--task", "ticket 5691", "--file", out_file)
        self.assertEqual((code, err), (0, ""))
        with open(out_file, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("- changed: `edit.txt`", text[:text.index("## The agent's handover.md")])
        self.assertIn("Left: the docs.", text)
        note = text[text.index("## While you drove"):]
        self.assertIn("- added: `owner.txt`", note)
        self.assertIn("- `make lint`: exit 0", note)
        self.assertNotIn("edit.txt", note, "the note covers only the time since the take")

    def test_command_a_bad_event_log_exits_2_and_writes_nothing(self):
        path, base = checkout(self)
        folder = mkdtemp(self)
        events = write(folder, "events.jsonl", '{"kind": "rm -rf"}\n')
        out_file = os.path.join(folder, "handover.md")
        code, out, err = self.run_main("pack", "--checkout", path, "--base", base, "--events", events,
                                       "--task", "ticket 5691", "--out", out_file)
        self.assertEqual(code, 2)
        self.assertIn("event log line 1", err)
        self.assertFalse(os.path.exists(out_file))

    def test_command_runs_as_a_script(self):
        path, base = checkout(self)
        out_file = os.path.join(mkdtemp(self), "handover.md")
        done = subprocess.run([sys.executable, SCRIPT, "pack", "--checkout", path, "--base", base, "--task", "control#6358",
                               "--out", out_file], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(out_file, encoding="utf-8") as handle:
            self.assertTrue(handle.read().startswith("# Take-over of `control#6358`\n\n" + RECORD_MARK + "\n"))


if __name__ == "__main__":
    unittest.main()
