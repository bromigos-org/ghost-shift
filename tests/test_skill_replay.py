"""The skill replay checker (ticket 4083, control#4402; scripts/skill_replay.py):
its report, its recommendation and every refusal. Offline: no model is
called and no model output is run.

The run records here are hand-made, as the checker's own input format; the
one shape taken from outside is a tool call of Claude Code's Skill tool,
whose input names the skill in `skill` (the tool's definition as Claude Code
offers it to a session: parameters `skill`, required, and `args`)."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

import fake_github  # noqa: F401  (sets up the import path)

import skill_replay as replay

CURRENT = "# Stand-ins\nWrite a fake for the service.\n"
CANDIDATE = "# Stand-ins\nA fake refuses what the real service refuses: unknown verbs get 405.\n"

GRADER = {
    "version": 1,
    "cases": {
        "corrected": {
            "task": "Write a fake HTTP server for the store's /items route (GET only).",
            "checks": [{"id": "refuses-unknown-verb", "contains": "405"},
                       {"id": "no-blanket-200", "absent": "send_response(200) # any"}],
        },
        "known_good": {
            "task": "Write a fake for the clock that returns a fixed time.",
            "checks": [{"id": "fixed-time", "contains": "FIXED"}],
        },
    },
}
SETTINGS = {"max_turns": 20, "temperature": 0, "tools": ["Read"], "thinking": False}
MODEL = "claude-opus-5-5"


def skill_call(name: str = "standins") -> dict:
    return {"name": "Skill", "input": {"skill": name}}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        for name, body in (("current.md", CURRENT), ("candidate.md", CANDIDATE)):
            with open(os.path.join(self.dir, name), "w", encoding="utf-8") as handle:
                handle.write(body)
        self.spec = {"skill": "standins", "skills": {"current": "current.md", "candidate": "candidate.md"},
                     "model": MODEL, "settings": copy.deepcopy(SETTINGS), "grader": copy.deepcopy(GRADER)}
        self.outputs = {
            ("current", "corrected"): "def do_GET(self): self.send_response(200) # any",
            ("current", "known_good"): "FIXED = 1700000000",
            ("candidate", "corrected"): "def do_PUT(self): self.send_error(405)",
            ("candidate", "known_good"): "FIXED = 1700000000",
        }
        self.calls = {key: [skill_call()] for key in self.outputs}

    def write_spec(self) -> str:
        path = os.path.join(self.dir, "spec.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.spec, handle)
        return path

    def runs(self) -> list:
        spec = replay.load_spec(self.write_spec())
        out = []
        for (skill, case), output in self.outputs.items():
            out.append({"skill": skill, "skill_sha256": spec["skill_sha256"][skill], "case": case,
                        "case_sha256": replay.case_sha256(case, self.spec["grader"]["cases"][case]),
                        "model": MODEL, "settings": copy.deepcopy(SETTINGS),
                        "grader_sha256": replay.grader_sha256(self.spec["grader"]),
                        "output": output, "tool_calls": list(self.calls[(skill, case)])})
        return out

    def run_main(self, runs) -> tuple[int, str, str]:
        spec_path = self.write_spec()
        runs_path = os.path.join(self.dir, "runs.json")
        with open(runs_path, "w", encoding="utf-8") as handle:
            json.dump(runs, handle)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = replay.main([spec_path, runs_path, "--json"])
        return code, out.getvalue(), err.getvalue()

    def report(self, runs=None) -> dict:
        code, out, err = self.run_main(self.runs() if runs is None else runs)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class Report(Fixture):
    def test_scores_both_skills_on_both_cases(self):
        rep = self.report()
        self.assertEqual(rep["results"]["current"]["corrected"]["score"],
                         {"passed": 0, "of": 2, "failed": ["refuses-unknown-verb", "no-blanket-200"]})
        self.assertEqual(rep["results"]["candidate"]["corrected"]["score"], {"passed": 2, "of": 2, "failed": []})
        self.assertEqual(rep["results"]["current"]["known_good"]["score"]["passed"], 1)
        self.assertEqual(rep["results"]["candidate"]["known_good"]["score"]["passed"], 1)

    def test_the_text_report_names_loading_and_score_apart(self):
        spec_path = self.write_spec()
        runs_path = os.path.join(self.dir, "runs.json")
        with open(runs_path, "w", encoding="utf-8") as handle:
            json.dump(self.runs(), handle)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(replay.main([spec_path, runs_path]), 0)
        text = out.getvalue()
        self.assertIn("candidate corrected  loaded: yes  score: 2/2", text)
        self.assertIn("Keep the candidate: yes", text)

    def test_output_is_never_run(self):
        # An answer holding code that would leave a file behind if it were
        # executed, imported or evaluated: it is graded as text only.
        marker = os.path.join(self.dir, "ran")
        payload = f"import pathlib; pathlib.Path({marker!r}).write_text('x')  # 405"
        self.outputs[("candidate", "corrected")] = f"```python\n{payload}\n```\n__import__('os').system('touch {marker}')"
        rep = self.report()
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(rep["results"]["candidate"]["corrected"]["score"]["passed"], 2,
                         "graded by its text: it says 405 and has no blanket 200")
        self.assertTrue(rep["keep_candidate"])


class Loading(Fixture):
    def test_loading_is_read_from_the_skill_tool_call(self):
        self.calls[("candidate", "known_good")] = [{"name": "Read", "input": {"file_path": "standins"}}]
        self.calls[("current", "corrected")] = [skill_call("other-skill")]
        rep = self.report()
        self.assertFalse(rep["results"]["candidate"]["known_good"]["loaded"])
        self.assertFalse(rep["results"]["current"]["corrected"]["loaded"], "another skill's load is not this one")
        self.assertTrue(rep["results"]["current"]["known_good"]["loaded"])
        self.assertEqual(rep["results"]["candidate"]["known_good"]["score"]["passed"], 1,
                         "the answer is scored whether or not the skill loaded")

    def test_loading_is_never_taken_from_the_answer_text(self):
        self.outputs[("candidate", "corrected")] += "\nI loaded the standins skill."
        self.calls[("candidate", "corrected")] = []
        rep = self.report()
        self.assertFalse(rep["results"]["candidate"]["corrected"]["loaded"])
        self.assertEqual(rep["results"]["candidate"]["corrected"]["score"]["passed"], 2)


class Recommends(Fixture):
    def test_keeps_a_candidate_that_fixes_and_keeps(self):
        rep = self.report()
        self.assertTrue(rep["keep_candidate"], rep["why"])

    def test_not_when_the_candidate_breaks_the_known_good_case(self):
        self.outputs[("candidate", "known_good")] = "now = time.time()"
        rep = self.report()
        self.assertFalse(rep["keep_candidate"])
        self.assertIn("known-good", rep["why"])

    def test_not_when_the_candidate_does_not_fix(self):
        self.outputs[("candidate", "corrected")] = "def do_GET(self): self.send_error(405)\nself.send_response(200) # any"
        rep = self.report()
        self.assertFalse(rep["keep_candidate"])
        self.assertIn("does not fix", rep["why"])

    def test_not_when_there_was_nothing_to_fix(self):
        self.outputs[("current", "corrected")] = "self.send_error(405)"
        self.assertFalse(self.report()["keep_candidate"])

    def test_not_when_the_candidate_did_not_load_where_it_fixed(self):
        self.calls[("candidate", "corrected")] = []
        rep = self.report()
        self.assertFalse(rep["keep_candidate"])
        self.assertIn("did not load", rep["why"])


class Refuses(Fixture):
    def refused(self, runs, says: str):
        code, out, err = self.run_main(runs)
        self.assertEqual(code, 2, out)
        self.assertEqual(out, "", "no report when refused")
        self.assertIn(says, err)

    def test_another_skill_text(self):
        runs = self.runs()
        runs[2]["skill_sha256"] = replay.sha256(b"an older candidate")
        self.refused(runs, "another text of the candidate skill")

    def test_a_skill_file_changed_after_recording(self):
        runs = self.runs()
        with open(os.path.join(self.dir, "current.md"), "a", encoding="utf-8") as handle:
            handle.write("One more line.\n")
        self.refused(runs, "another text of the current skill")

    def test_a_relabelled_case(self):
        runs = self.runs()
        # The same task and checks under the other case's name.
        self.spec["grader"]["cases"]["known_good"] = copy.deepcopy(self.spec["grader"]["cases"]["corrected"])
        runs = self.runs()
        runs[0]["case"], runs[1]["case"] = "known_good", "corrected"
        self.refused(runs, "recorded on another case")

    def test_a_changed_task(self):
        runs = self.runs()
        self.spec["grader"]["cases"]["corrected"]["task"] += " Also PUT."
        self.refused(runs, "recorded on another case")

    def test_another_model(self):
        runs = self.runs()
        runs[1]["model"] = "claude-sonnet-5-5"
        self.refused(runs, "another model")

    def test_other_settings(self):
        runs = self.runs()
        runs[3]["settings"]["max_turns"] = 21
        self.refused(runs, "other settings")

    def test_settings_types_are_strict(self):
        for key, value in (("max_turns", 20.0), ("temperature", False), ("thinking", 0)):
            runs = self.runs()
            runs[0]["settings"][key] = value
            with self.subTest(key=key):
                self.refused(runs, "other settings")

    def test_another_grader(self):
        runs = self.runs()
        self.spec["grader"]["version"] = 2
        self.refused(runs, "another grader")
        runs = self.runs()
        runs[0]["grader_sha256"] = replay.sha256(b"grader v0")
        self.refused(runs, "another grader")

    def test_a_missing_pair(self):
        self.refused(self.runs()[:3], "no run for candidate/known_good")

    def test_a_repeated_pair(self):
        runs = self.runs()
        self.refused(runs + [runs[0]], "recorded twice")

    def test_malformed_records(self):
        for bad in (None, [], "run", {"skill": "current"}):
            with self.subTest(bad=bad):
                self.refused([bad] + self.runs()[1:], "run 0")
        runs = self.runs()
        runs[0]["extra"] = 1
        self.refused(runs, "unknown ['extra']")
        runs = self.runs()
        runs[0]["output"] = {"text": "405"}
        self.refused(runs, "output is not text")
        runs = self.runs()
        runs[0]["tool_calls"] = [None]
        self.refused(runs, "tool_calls")
        runs = self.runs()
        runs[0]["skill"] = ["current"]
        self.refused(runs, "unknown skill or case")
        self.refused({"runs": []}, "not a list")

    def test_a_spec_with_the_same_skill_twice(self):
        with open(os.path.join(self.dir, "candidate.md"), "w", encoding="utf-8") as handle:
            handle.write(CURRENT)
        self.refused([], "same text")

    def test_a_spec_with_a_bad_check(self):
        self.spec["grader"]["cases"]["known_good"]["checks"] = [{"id": "x", "contains": "a", "absent": "b"}]
        self.refused([], "a check is an object")


if __name__ == "__main__":
    unittest.main()
