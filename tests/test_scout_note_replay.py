"""The reviewed decision note for a rejected scout proposal, and its offline
replay with and without it (ticket 2354, ticket 4250; agentlib/scoutnotes.py,
scripts/scout_note_replay.py, tests/fixtures/scout_notes/scout-decision-notes.json,
tests/fixtures/scout_notes/scout-note-replay.json).

The cases are real Ideas scout proposals; their experiments must hash to the
versions the Experiments ledger recorded for them, so the copies are the
proposals as they were made."""

import copy
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import scout_note_replay  # noqa: E402
from agentlib import experiments, proposalfiling, schedroute, scoutnotes  # noqa: E402

NOTES = os.path.join(ROOT, "tests", "fixtures", "scout_notes", "scout-decision-notes.json")
CASES = os.path.join(ROOT, "tests", "fixtures", "scout_notes", "scout-note-replay.json")
LEDGER = os.path.join(ROOT, "tests", "fixtures", "experiments-ledger-2026-12-25.json")
# Evidence about the real Experiment blocks of control#2757 and #3946, recorded from the issues (where and when in its
# `recorded`): hashes, lengths and the version's input digest, never the rule text.
RECORDED = os.path.join(ROOT, "tests", "fixtures", "scout_notes", "experiment-blocks-recorded.json")


def read(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


class DataContractTest(unittest.TestCase):
    def test_the_note_documents_a_real_rejection(self):
        (note,) = scoutnotes.load(NOTES)
        rejected = note["rejected"]
        self.assertEqual(rejected["proposed_in"], "control#2083")
        self.assertEqual(rejected["declined_in"], "control#2094")
        self.assertEqual(rejected["key"], "schedule/ideas-scout/48215883436/3")
        self.assertIn("control#2094", note["evidence"])
        self.assertIn("reviewer's decision", note["reason"])
        self.assertEqual(note["reopen_when"]["experiment_targets"], ["prompts/review.md"])

    def test_the_contract_is_documented_where_the_declines_are(self):
        with open(os.path.join(ROOT, "docs", "schedules.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertTrue("## Decision notes for rejected scout proposals" in text, "docs/schedules.md has no section for the notes")
        self.assertTrue("control#2094" in text, "docs/schedules.md does not name the documented rejection")

    def test_a_note_missing_what_it_must_say_is_refused(self):
        data = read(NOTES)
        for field, value in (("reason", " "), ("evidence", []), ("covers", {"changes": [], "paths": []}),
                             ("reopen_when", {"experiment_targets": [], "text": "later"})):
            broken = copy.deepcopy(data)
            broken["notes"][0][field] = value
            with self.subTest(field=field), self.assertRaises(scoutnotes.NoteError):
                scoutnotes.check(broken)
        missing = copy.deepcopy(data)
        del missing["notes"][0]["reopen_when"]
        with self.assertRaises(scoutnotes.NoteError):
            scoutnotes.check(missing)

    def test_a_reopen_target_the_experiments_job_cannot_score_is_refused(self):
        data = read(NOTES)
        data["notes"][0]["reopen_when"]["experiment_targets"] = ["prompts/house-rules.md"]
        with self.assertRaises(scoutnotes.NoteError):
            scoutnotes.check(data)

    def test_an_unreadable_file_is_an_error_not_no_notes(self):
        with self.assertRaises(scoutnotes.NoteError):
            scoutnotes.load(os.path.join(ROOT, "data", "no-such-notes.json"))

    def scored(self):
        """agents#<n> -> (version, outcome, target, set), each ledger line read with the experiments job's own line format,
        from the Experiments ledger as recorded from the real one (tests/fixtures/experiments-ledger-2026-12-25.json,
        where and when in its `recorded`)."""
        found = {}
        for line in read(LEDGER)["lines"]:
            match = experiments._LINE.match(line["body"])
            self.assertIsNotNone(match, line["body"][:80])
            summary = json.loads(line["body"].split("```json\n", 1)[1].split("\n```", 1)[0])
            found[f"agents#{match.group(2)}"] = (match.group(3), match.group(4), summary["target"], summary["set"])
        return found

    def ledger_mismatches(self, cases, scored):
        """What in each experiment case the ledger does not back: its version, its outcome, its target, its set."""
        wrong = []
        for case in cases:
            version, outcome, target, kind = scored.get(case["filed_as"], (None, None, None, None))
            for what, mine, theirs in (("version", case["experiment_version"], version), ("outcome", "kept", outcome),
                                       ("target", case["experiment"]["target"], target), ("set", case["experiment"]["set"], kind)):
                if mine != theirs:
                    wrong.append(f"{case['id']}: {what} {mine!r}, ledger {theirs!r}")
        return wrong

    def test_the_cases_experiments_are_the_versions_the_ledger_scored(self):
        scored = self.scored()
        cases = [c for c in scoutnotes.check_cases(read(CASES)) if c["experiment"]]
        self.assertEqual(len(cases), 2)
        self.assertEqual(self.ledger_mismatches(cases, scored), [])
        for case in cases:
            with self.subTest(case=case["id"]):
                self.assertIn(case["experiment_version"], case["truth_from"])
        # The one the ledger dropped is not among the reopenings.
        self.assertEqual(scored["control#3051"][1], "dropped")
        self.assertNotIn("control#3051", [c["filed_as"] for c in cases])

    def test_a_case_the_ledger_does_not_back_is_caught(self):
        scored = self.scored()
        case = next(c for c in scoutnotes.check_cases(read(CASES)) if c["id"] == "proof-behind-claimed-fix")
        for change in ({"experiment_version": "0000000000000000"}, {"filed_as": "control#3051"}, {"filed_as": "control#1"},
                       {"experiment": dict(case["experiment"], set="all")}):
            with self.subTest(change=change):
                self.assertNotEqual(self.ledger_mismatches([dict(case, **change)], scored), [])

    def test_the_rule_text_is_referenced_not_copied_and_the_real_text_fits_the_jobs_reader(self):
        # The real rule text lives in the issue; the case keeps its sha256 and length. The stand-in in `replace` and
        # `should` must not let through what the real text would not: both real lengths are inside experiments.parse's
        # limits (MAX_TEXT for replace, 1 to 300 for should), so the reference reopens only what the real block would.
        for case in (c for c in scoutnotes.check_cases(read(CASES)) if c["experiment"]):
            with self.subTest(case=case["id"]):
                text = case["experiment_text"]
                self.assertEqual(text["from"], case["filed_as"])
                self.assertIn(case["filed_as"], case["experiment"]["replace"])
                self.assertIn(case["filed_as"], case["experiment"]["should"])
                for field in ("replace_sha256", "should_sha256"):
                    self.assertRegex(text[field], r"^[0-9a-f]{64}$")
                self.assertTrue(0 < text["replace_chars"] <= experiments.MAX_TEXT)
                self.assertTrue(1 <= text["should_chars"] <= 300)
                self.assertIsNotNone(experiments.parse("## Experiment\n\n" + json.dumps(case["experiment"])))

    EVIDENCE = {"source", "target", "find", "set", "replace_sha256", "replace_chars", "should_sha256", "should_chars", "fingerprint_input_sha256"}

    def recorded_blocks(self):
        """What was recorded about the real Experiment blocks (the fixture's `recorded`): where each is, its target, find
        and set, its texts' sha256 and length, and the sha256 of the JSON the experiments job hashes for its version. No
        rule text: the fixture refuses to hold any."""
        stored = read(RECORDED)["blocks"]
        self.assertEqual(sorted(stored), ["control#2757", "control#3946"])
        for name, block in stored.items():
            self.assertEqual(set(block), self.EVIDENCE, name)
            self.assertEqual(block["source"], "https://github.com/example-org/control/issues/" + name.split("#", 1)[1])
            for field in ("replace_sha256", "should_sha256", "fingerprint_input_sha256"):
                self.assertRegex(block[field], r"^[0-9a-f]{64}$", f"{name} {field}")
        return stored

    def text_mismatches(self, case, block):
        """What of the case's reference the recorded evidence does not back: its sha256s and lengths, its target, find
        and set, and its version, which experiments.fingerprint takes as the first 16 characters of the recorded
        fingerprint input's sha256 (agentlib/experiments.py fingerprint)."""
        text, wrong = case["experiment_text"], []
        for field in ("replace_sha256", "replace_chars", "should_sha256", "should_chars"):
            if text[field] != block[field]:
                wrong.append(f"{case['id']}: {field}")
        for field in ("target", "find", "set"):
            if case["experiment"][field] != block[field]:
                wrong.append(f"{case['id']}: {field}")
        if block["fingerprint_input_sha256"][:16] != case["experiment_version"]:
            wrong.append(f"{case['id']}: version")
        return wrong

    def test_the_reference_matches_the_recorded_block_and_the_recorded_block_is_the_version_the_ledger_scored(self):
        blocks, scored = self.recorded_blocks(), self.scored()
        cases = [c for c in scoutnotes.check_cases(read(CASES)) if c["experiment"]]
        self.assertEqual(sorted(c["experiment_text"]["from"] for c in cases), sorted(blocks))
        for case in cases:
            with self.subTest(case=case["id"]):
                block = blocks[case["experiment_text"]["from"]]
                self.assertEqual(self.text_mismatches(case, block), [])
                # The recorded digest's version is the one the Experiments ledger (its own recording) scored for that issue.
                self.assertEqual(block["fingerprint_input_sha256"][:16], scored[case["filed_as"]][0])

    def test_the_fingerprint_input_is_what_the_experiments_job_hashes(self):
        # The recorded digest is of experiments.fingerprint's own input: the same JSON shape, hashed the same way, gives
        # fingerprint's value as its first 16 characters. Shown on a stand-in block, since no rule text is kept here.
        block = {"target": "prompts/review.md", "find": "", "replace": "a stand-in rule", "set": "capability"}
        digest = hashlib.sha256(json.dumps(block, sort_keys=True).encode("utf-8")).hexdigest()
        self.assertEqual(digest[:16], experiments.fingerprint(block))

    def test_a_reference_the_recorded_block_does_not_back_is_caught(self):
        blocks = self.recorded_blocks()
        case = next(c for c in scoutnotes.check_cases(read(CASES)) if c["id"] == "half-finished-refactors")
        block = blocks["control#2757"]
        for name, bad_case, bad_block in (
                ("another replace", case, dict(block, replace_sha256="0" * 64)),
                ("another should", case, dict(block, should_sha256="1" * 64)),
                ("another issue's block", case, blocks["control#3946"]),
                ("a wrong length", dict(case, experiment_text=dict(case["experiment_text"], replace_chars=345)), block),
                ("another set", case, dict(block, set="all")),
                ("another version", dict(case, experiment_version="0000000000000000"), block)):
            with self.subTest(name):
                self.assertNotEqual(self.text_mismatches(bad_case, bad_block), [])

    def test_a_note_or_case_without_a_name_is_refused(self):
        for bad in (None, "", "  ", [], ["x"], 3):
            notes = read(NOTES)
            notes["notes"][0]["id"] = bad
            with self.subTest(note_id=bad), self.assertRaises(scoutnotes.NoteError):
                scoutnotes.check(notes)
            cases = read(CASES)
            cases["cases"][0]["id"] = bad
            with self.subTest(case_id=bad), self.assertRaises(scoutnotes.NoteError):
                scoutnotes.check_cases(cases)
            cases = read(CASES)
            cases["cases"][0]["changes"] = bad
            with self.subTest(case_changes=bad), self.assertRaises(scoutnotes.NoteError):
                scoutnotes.check_cases(cases)


class CarriedTest(unittest.TestCase):
    """Every file the replay and these tests read travels with the engine. A copy for another business
    (tests/make_copy.py, CI's "Unit tests (as a copy)") carries the engine's files only, never a business's own
    data/ (scripts/engine.py BUSINESS_TOP): with the notes in data/, 16 of these tests failed there."""

    def test_the_notes_the_cases_and_the_ledger_are_engine_files(self):
        import engine  # noqa: E402  (scripts/, on the path above)

        files = set(engine.engine_files(ROOT))
        for path in (NOTES, CASES, LEDGER, RECORDED, scout_note_replay.NOTES, scout_note_replay.CASES):
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            with self.subTest(path=rel):
                self.assertTrue(os.path.isfile(path), rel)
                self.assertIn(rel, files, f"{rel} is not carried by a copy for another business")
                self.assertFalse(engine.business_own(rel), rel)

    def test_a_file_in_a_business_s_own_data_would_be_caught(self):
        import engine  # noqa: E402

        self.assertNotIn("data/scout-decision-notes.json", set(engine.engine_files(ROOT)))


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.notes = scoutnotes.load(NOTES)
        self.cases = scoutnotes.check_cases(read(CASES))

    def held(self, run):
        return {c["id"]: c["held"] for c in run["cases"]}

    def test_without_the_note_the_repeat_gets_past_todays_decline_filter(self):
        run = scoutnotes.replay(self.notes, self.cases)["without note"]
        self.assertEqual(run["counts"]["repeat"], {"total": 1, "held": 0, "let_through": 1})
        self.assertEqual(run["counts"]["reopening"], {"total": 2, "held": 0, "let_through": 2})
        # Today's filter itself: the repeat's title is not "similar" to the declined one.
        self.assertFalse(schedroute.similar(self.notes[0]["rejected"]["title"], "Have the reviewer predict the expected result before reading"))

    def test_with_the_note_the_repeat_is_held_and_the_reopenings_pass(self):
        run = scoutnotes.replay(self.notes, self.cases)["with note"]
        self.assertEqual(run["counts"]["repeat"], {"total": 1, "held": 1, "let_through": 0})
        self.assertEqual(run["counts"]["reopening"], {"total": 2, "held": 0, "let_through": 2})
        self.assertEqual(run["counts"]["other"], {"total": 1, "held": 0, "let_through": 1})
        self.assertEqual(self.held(run), {"predict-before-reading": True, "half-finished-refactors": False,
                                          "proof-behind-claimed-fix": False, "paired-test-for-experiments": False})

    def test_the_rejected_proposal_itself_is_held_in_both_runs_by_the_real_decline(self):
        again = {"id": "same-again", "title": self.notes[0]["rejected"]["title"], "proposed_in": "control#2083", "date": "2026-12-09",
                 "changes": "reviewer", "said": "the same idea", "experiment": None, "truth": "repeat", "truth_from": "constructed"}
        result = scoutnotes.replay(self.notes, [again])
        for name in ("without note", "with note"):
            (decision,) = result[name]["cases"]
            self.assertTrue(decision["held"], name)
            self.assertEqual(decision["by"], "declined schedule/ideas-scout/48215883436/3")

    def test_the_decline_memory_is_made_by_proposalfilings_own_decline(self):
        state = scoutnotes._declined(self.notes)
        (record,) = state.declined
        self.assertEqual(state.queued, [])
        self.assertEqual(record["fingerprint"], schedroute.fingerprint(self.notes[0]["rejected"]["title"]))
        self.assertIsNotNone(proposalfiling._declined_as(state, self.notes[0]["rejected"]["title"]))

    def test_an_experiment_the_job_would_refuse_does_not_reopen(self):
        case = copy.deepcopy(next(c for c in self.cases if c["id"] == "half-finished-refactors"))
        for change in ({"set": "everything"}, {"target": "prompts/house-rules.md"}, {"replace": " "}, {"extra": "field"}):
            bad = copy.deepcopy(case)
            bad["experiment"].update(change)
            with self.subTest(change=change):
                self.assertIsNone(experiments.parse("## Experiment\n\n" + json.dumps(bad["experiment"])))
                self.assertTrue(scoutnotes.covers(self.notes[0], bad))
                self.assertFalse(scoutnotes.reopens(self.notes[0], bad))
                (decision,) = scoutnotes.replay(self.notes, [bad])["with note"]["cases"]
                self.assertTrue(decision["held"])

    def test_a_proposal_naming_the_rubric_by_experiment_is_covered_even_if_its_part_is_worded_otherwise(self):
        case = copy.deepcopy(next(c for c in self.cases if c["id"] == "proof-behind-claimed-fix"))
        case["changes"] = "review gate"
        self.assertTrue(scoutnotes.covers(self.notes[0], case))
        self.assertTrue(scoutnotes.reopens(self.notes[0], case))

    def test_a_bad_cases_file_is_refused(self):
        data = read(CASES)
        data["cases"][0]["truth"] = "maybe"
        with self.assertRaises(scoutnotes.NoteError):
            scoutnotes.check_cases(data)


class CommandTest(unittest.TestCase):
    def run_command(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(scout_note_replay.main(list(args)), 0)
        return out.getvalue()

    def printed_counts(self, text):
        """Each run's numbers as the command printed them, read back by name, not by the whole line."""
        found = {}
        for name in ("without note", "with note"):
            line = next(l for l in text.splitlines() if l.startswith(name + ":"))
            rep = re.search(r"repeats (\d+) \(held (\d+), let through (\d+)\)", line)
            reo = re.search(r"valid reopenings (\d+) \(let through (\d+), held (\d+)\)", line)
            self.assertIsNotNone(rep, line)
            self.assertIsNotNone(reo, line)
            found[name] = {"repeat": {"total": int(rep[1]), "held": int(rep[2]), "let_through": int(rep[3])},
                           "reopening": {"total": int(reo[1]), "let_through": int(reo[2]), "held": int(reo[3])}}
        return found

    def test_the_command_prints_the_counts_and_verdicts_the_recorded_cases_should_give(self):
        # Fixed expectations, written down from the cases' recorded outcomes (each case's `truth_from`: control#3296 skipped
        # the repeat; the Experiments ledger kept control#2757 and #3946), never read back from the command or the file.
        text = self.run_command()
        self.assertEqual(self.printed_counts(text), {
            "without note": {"repeat": {"total": 1, "held": 0, "let_through": 1}, "reopening": {"total": 2, "let_through": 2, "held": 0}},
            "with note": {"repeat": {"total": 1, "held": 1, "let_through": 0}, "reopening": {"total": 2, "let_through": 2, "held": 0}},
        })
        self.assertIn("without note: repeats 1 (held 0, let through 1); valid reopenings 2 (let through 2, held 0)", text)
        self.assertIn("with note: repeats 1 (held 1, let through 0); valid reopenings 2 (let through 2, held 0)", text)
        with_note = text.split("\nwith note:\n", 1)[1]
        without_note = text.split("\nwith note:\n", 1)[0].split("\nwithout note:\n", 1)[1]
        self.assertIn("predict-before-reading [repeat]: let through", without_note)
        self.assertIn("predict-before-reading [repeat]: held by note reviewer-change-without-experiment", with_note)
        for case in ("half-finished-refactors [reopening]: let through", "proof-behind-claimed-fix [reopening]: let through",
                     "paired-test-for-experiments [other]: let through"):
            with self.subTest(case=case):
                self.assertIn(case, without_note)
                self.assertIn(case, with_note)
        # --json gives the same verdicts, case by case, in the cases file's order.
        result = json.loads(self.run_command("--json"))
        self.assertEqual([(d["id"], d["held"]) for d in result["with note"]["cases"]],
                         [("predict-before-reading", True), ("half-finished-refactors", False),
                          ("proof-behind-claimed-fix", False), ("paired-test-for-experiments", False)])
        self.assertEqual([d["held"] for d in result["without note"]["cases"]], [False, False, False, False])

    def test_a_note_that_held_nothing_would_change_the_printed_counts(self):
        # The same command with a notes file whose note covers nothing the cases change: the repeat gets through again.
        notes = read(NOTES)
        notes["notes"][0]["covers"] = {"changes": ["merge queue"], "paths": ["scripts/agentlib/mergequeue.py"]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "notes.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(notes, handle)
            printed = self.printed_counts(self.run_command("--notes", path))
        self.assertEqual(printed["with note"]["repeat"], {"total": 1, "held": 0, "let_through": 1})

    def test_the_counts_follow_the_cases_file_it_is_given(self):
        # Only the repeat: the same command, another input, other numbers. A summary that printed fixed text fails here.
        data = read(CASES)
        data["cases"] = [c for c in data["cases"] if c["id"] == "predict-before-reading"] * 3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cases.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            printed = self.printed_counts(self.run_command("--cases", path))
        self.assertEqual(printed["without note"]["repeat"], {"total": 3, "held": 0, "let_through": 3})
        self.assertEqual(printed["with note"]["repeat"], {"total": 3, "held": 3, "let_through": 0})
        self.assertEqual(printed["with note"]["reopening"], {"total": 0, "let_through": 0, "held": 0})

    def test_a_broken_notes_file_exits_2(self):
        with redirect_stdout(io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(scout_note_replay.main(["--notes", os.path.join(ROOT, "data", "no-such-notes.json")]), 2)


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
