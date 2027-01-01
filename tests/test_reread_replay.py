"""Rereads after compaction: the replay-only stall signal and its report
(ticket 4082, control#4401; agentlib/rereadwatch.py, scripts/reread_replay.py).

Messages are in the CLIs' own shapes: Claude Code's stream-json (the
`compact_boundary` system message is @anthropic-ai/claude-agent-sdk
0.3.355's `SDKCompactBoundaryMessage`) and OpenCode's `--format json` tool
parts, as tests/test_no_progress_stop.py feeds the live rule.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import reread_replay  # noqa: E402
from agentlib import progresswatch, rereadwatch  # noqa: E402

CASES = os.path.join(HERE, "fixtures", "reread_replay", "cases.json")
COMPACT = {"type": "system", "subtype": "compact_boundary", "session_id": "s", "uuid": "u", "compact_metadata": {"trigger": "auto", "pre_tokens": 150000}}


class Run:
    """A Claude Code run, message by message, into a signal."""

    def __init__(self, rereads=3):
        self.signal, self.n = rereadwatch.RereadSignal(rereads), 0

    def call(self, name, args, result):
        self.n += 1
        self.signal.see({"type": "assistant", "message": {"id": f"m{self.n}", "content": [{"type": "tool_use", "id": f"t{self.n}", "name": name, "input": args}]}})
        self.signal.see({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{self.n}", "content": result}]}})

    def read(self, path, text=None, **span):
        self.call("Read", {"file_path": path, **span}, text if text is not None else f"contents of {path}")

    def compact(self):
        self.signal.see(COMPACT)


class Signal(unittest.TestCase):
    def test_rereads_after_a_compaction_with_nothing_new_flag(self):
        run = Run()
        for path in "abc":
            run.read(path)
        run.compact()
        run.read("a")
        run.read("b")
        self.assertFalse(run.signal.flagged)
        run.read("c")
        self.assertEqual((run.signal.flag_turn, run.signal.flag_path), (6, "c"))

    def test_the_same_rereads_without_a_compaction_never_flag(self):
        run = Run()
        for _ in range(4):
            for path in "abc":
                run.read(path)
        self.assertFalse(run.signal.flagged)
        self.assertEqual(run.signal.compactions, 0)

    def test_a_new_tool_result_resets_the_streak(self):
        run = Run()
        for path in "abc":
            run.read(path)
        run.compact()
        run.read("a")
        run.read("b")
        run.call("Bash", {"command": "pytest"}, "1 failed")
        run.read("c")
        run.read("a")
        self.assertFalse(run.signal.flagged)
        run.read("b")
        self.assertTrue(run.signal.flagged)

    def test_a_write_resets_the_streak(self):
        run = Run()
        for path in "abc":
            run.read(path)
        run.compact()
        run.read("a")
        run.read("b")
        run.call("Edit", {"file_path": "a", "old_string": "x", "new_string": "y"}, "The file a has been updated.")
        run.read("c")
        run.read("b")
        self.assertFalse(run.signal.flagged)

    def test_a_file_changed_since_its_last_read_is_new_material(self):
        run = Run()
        for path in "abc":
            run.read(path)
        run.compact()
        run.read("a", "a, changed")
        run.read("b")
        run.read("c")
        self.assertFalse(run.signal.flagged)

    def test_another_slice_of_a_file_is_not_a_reread(self):
        run = Run()
        run.read("a", "lines 1-10")
        run.compact()
        for start in (10, 20, 30):
            run.read("a", "lines 1-10", offset=start, limit=10)
        self.assertFalse(run.signal.flagged)

    def test_a_first_read_after_the_compaction_is_not_a_reread(self):
        run = Run()
        run.read("a", "same")
        run.compact()
        for path in "xyz":
            run.read(path, "same")
        self.assertFalse(run.signal.flagged)

    def test_content_seen_elsewhere_is_not_a_reread_of_this_file(self):
        # Each file now says what another file said before: no new digest, but not what this file said last.
        run = Run()
        run.read("a", "one")
        run.read("b", "two")
        run.read("c", "three")
        run.compact()
        run.read("a", "two")
        run.read("b", "three")
        run.read("c", "one")
        self.assertFalse(run.signal.flagged)
        run.read("a", "two")
        run.read("b", "three")
        self.assertFalse(run.signal.flagged)
        run.read("c", "one")
        self.assertTrue(run.signal.flagged)

    def interleaved(self, boundary):
        """Three rereads asked in one message, the boundary, then their results."""
        signal = rereadwatch.RereadSignal(3)
        for n, path in enumerate("abc"):
            signal.see({"type": "assistant", "message": {"id": f"m{n}", "content": [{"type": "tool_use", "id": f"t{n}", "name": "Read", "input": {"file_path": path}}]}})
            signal.see({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": f"text of {path}"}]}})
        signal.see(COMPACT)
        signal.see({"type": "assistant", "message": {"id": "m9", "content": [
            {"type": "tool_use", "id": f"r{n}", "name": "Read", "input": {"file_path": path}} for n, path in enumerate("abc")]}})
        signal.see(boundary)
        signal.see({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"r{n}", "content": f"text of {path}"} for n, path in enumerate("abc")]}})
        return signal

    def test_results_of_reads_asked_before_a_compaction_do_not_count(self):
        self.assertFalse(self.interleaved(COMPACT).flagged)

    def test_results_of_reads_asked_before_a_write_do_not_count(self):
        write = {"type": "assistant", "message": {"id": "w", "content": [{"type": "tool_use", "id": "w1", "name": "Write", "input": {"file_path": "d", "content": "x"}}]}}
        self.assertFalse(self.interleaved(write).flagged)

    def test_the_same_interleaving_with_no_boundary_flags(self):
        self.assertTrue(self.interleaved({"type": "system", "subtype": "init"}).flagged)

    def test_opencode_shapes(self):
        signal = rereadwatch.RereadSignal(2)

        def read(n, path):
            signal.see({"type": "tool_use", "part": {"callID": f"c{n}", "tool": "read",
                                                     "state": {"status": "completed", "input": {"filePath": path}, "output": f"text of {path}"}}})
            signal.see({"type": "step_finish", "part": {"id": f"s{n}"}})
        read(1, "a")
        read(2, "b")
        signal.see({"type": "compaction", "part": {"id": "p", "type": "compaction", "auto": True}})
        read(3, "a")
        read(4, "b")
        # OpenCode's result comes before its step_finish: the flag counts finished turns, as the live rule's turns_seen does.
        self.assertEqual((signal.compactions, signal.flag_turn), (1, 3))

    def test_it_holds_no_process_and_stops_nothing(self):
        with open(rereadwatch.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for word in ("signal.", "os.kill", "killpg", "subprocess", "urllib", "_kill"):
            self.assertNotIn(word, source)
        self.assertFalse(hasattr(rereadwatch.RereadSignal(), "wrap"))


class Report(unittest.TestCase):
    def test_the_fixture_report(self):
        rule = {"turns": 30, "repeats": 5}
        found = reread_replay.report([reread_replay.replay(c, rule, 3) for c in reread_replay.load(CASES)], [], rule, 3)
        rows = {r["id"]: r for r in found["cases"]}
        self.assertEqual((rows["loop-claude"]["flag_turn"], rows["loop-claude"]["stop_turn"], rows["loop-claude"]["stop"]), (12, 58, "looping"))
        self.assertEqual((rows["loop-opencode"]["flag_turn"], rows["loop-opencode"]["stop_turn"]), (6, 19))
        self.assertEqual(found["loops"], {"runs": 2, "flagged": 2, "live_stopped": 2, "sooner": 2, "turns_saved": [13, 46],
                                          "never_stopped": 0, "never_stopped_flagged": 0})
        self.assertEqual(found["completed"], {"runs": 2, "false_alarms": 1})
        self.assertIsNone(rows["completed-clean"]["flag_turn"])

    def test_the_live_stop_matches_progresswatch_fed_the_same_messages(self):
        case = next(c for c in reread_replay.load(CASES) if c["id"] == "loop-opencode")
        watch = progresswatch.ProgressWatch(turns=30, repeats=5, moved=lambda: False)
        for message in case["messages"]:
            watch.see(message)
            if watch.hit:
                break
        self.assertEqual((watch.reason, watch.turns_seen), ("looping", 19))
        self.assertEqual(reread_replay.replay(case, {"turns": 30, "repeats": 5}, 3)["stop_turn"], 19)

    def test_no_live_module_imports_the_signal(self):
        self.assertEqual(reread_replay.live_importers(), [])

    def test_every_import_form_is_found(self):
        forms = {
            "plain.py": "import agentlib.rereadwatch\n",
            "from_package.py": "from agentlib import progresswatch, rereadwatch\n",
            "multiline.py": "from agentlib import (\n    progresswatch,\n    rereadwatch,\n)\n",
            "from_module.py": "from agentlib.rereadwatch import RereadSignal\n",
            "relative.py": "from .rereadwatch import RereadSignal\n",
            "aliased.py": "from agentlib import rereadwatch as rw\n",
            "dynamic.py": "import importlib\nimportlib.import_module('agentlib.rereadwatch')\n",
            "broken.py": "def (:\n",
        }
        with tempfile.TemporaryDirectory() as root:
            for name, body in forms.items():
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write(body)
            with open(os.path.join(root, "clean.py"), "w", encoding="utf-8") as handle:
                handle.write("# rereadwatch is named only in a comment\nfrom agentlib import progresswatch\nNAME = 'rereadwatch'\n")
            found = reread_replay.live_importers(root)
        base = os.path.basename(root)
        expected = sorted(os.path.join(base, name) for name in forms if name != "broken.py")
        self.assertEqual(found, sorted(expected + [os.path.join(base, "broken.py") + " (cannot be read or parsed)"]))

    def test_a_loop_the_live_rule_never_stopped_is_not_counted_as_sooner(self):
        with tempfile.TemporaryDirectory() as root:
            # Six rereads after a compaction, and the recording ends before 5 repeats or 30 idle turns.
            lines = []
            for n, path in enumerate(["a", "b", "c", "a", "b", "c", "a", "b", "c"]):
                lines.append({"type": "assistant", "message": {"id": f"m{n}", "content": [{"type": "tool_use", "id": f"t{n}", "name": "Read", "input": {"file_path": path}}]}})
                lines.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": f"text of {path}"}]}})
                if n == 2:
                    lines.append(COMPACT)
            with open(os.path.join(root, "short.jsonl"), "w", encoding="utf-8") as handle:
                handle.write("".join(json.dumps(line) + "\n" for line in lines))
            with open(os.path.join(root, "cases.json"), "w", encoding="utf-8") as handle:
                json.dump({"cases": [{"id": "short", "outcome": "loop", "stream": "short.jsonl"}]}, handle)
            rule = {"turns": 30, "repeats": 5}
            row = reread_replay.replay(reread_replay.load(os.path.join(root, "cases.json"))[0], rule, 3)
            found = reread_replay.report([row], [], rule, 3)
        self.assertEqual((row["flag_turn"], row["stop_turn"], row["turns"]), (6, None, 9))
        self.assertEqual(found["loops"], {"runs": 1, "flagged": 1, "live_stopped": 0, "sooner": 0, "turns_saved": [],
                                          "never_stopped": 1, "never_stopped_flagged": 1})
        said = reread_replay.text(found)
        self.assertIn("short: first flag at turn 6; the live rule never stopped it (the recording ends at turn 9)", said)
        self.assertNotIn("turns sooner", said)

    def test_an_importer_is_found_and_fails_the_run(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "agentlib"))
            with open(os.path.join(root, "work.py"), "w", encoding="utf-8") as handle:
                handle.write("from agentlib import progresswatch, rereadwatch\n")
            self.assertEqual(reread_replay.live_importers(root), [os.path.join(os.path.basename(root), "work.py")])

    def test_the_command(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = reread_replay.main([CASES])
        self.assertEqual(code, 0)
        said = out.getvalue()
        self.assertIn("loop-claude: first flag at turn 12, live stop (looping) at turn 58: 46 turns sooner", said)
        self.assertIn("False alarms on completed runs: 1 of 2.", said)
        self.assertIn("Live runs: replay only.", said)

    def test_cases_that_cannot_be_read_exit_2(self):
        with tempfile.TemporaryDirectory() as root:
            bad = [{"cases": []}, {"cases": [{"id": "x", "outcome": "maybe", "stream": "a.jsonl"}]},
                   {"cases": [{"id": "x", "outcome": "loop", "stream": "../a.jsonl"}]},
                   {"cases": [{"id": "x", "outcome": "loop", "stream": "missing.jsonl"}]}]
            for data in bad:
                path = os.path.join(root, "cases.json")
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(data, handle)
                with self.assertRaises(reread_replay.CaseError):
                    reread_replay.load(path)
            err = io.StringIO()
            from contextlib import redirect_stderr
            with redirect_stderr(err):
                self.assertEqual(reread_replay.main([path]), 2)


if __name__ == "__main__":
    unittest.main()
