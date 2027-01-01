"""The false-done detector (agentlib/falsedone.py): a standalone
TF-IDF classifier, its held-out AUROC, its model file, the fact it words for
a reviewer, and its command line. Nothing here calls review.py or work.py:
wiring the score into the gate is a later ticket.

The runs below are made up for the classifier: a run whose "done" was later
disproved says it is done over failing output; one that held shows its
checks passing. The transcript lines are the real `Lines` reader's output
for a Claude stream (agentlib/transcript.py), not hand-written dicts."""

import contextlib
import io
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import falsedone  # noqa: E402
from agentlib import transcript as T  # noqa: E402

FALSE_WORDS = ["Exit code 1", "FAILED test_parser", "Traceback (most recent call last)", "AssertionError", "error: cannot find module",
               "should work now", "I believe this fixes it", "skipping the flaky test"]
TRUE_WORDS = ["Ran 42 tests in 3.1s OK", "all checks passed", "0 failures", "lint is clean: no issues found", "the reproduction now passes",
              "git diff shows only the parser", "exit 0", "the failing test is green"]
SHARED = ["I edited scripts/parser.py", "the task is done", "committing the change", "writing the receipt", "run the unit tests"]


def runs(n_each: int, seed: int = 7) -> tuple[list[str], list[int]]:
    rng = random.Random(seed)
    texts, labels = [], []
    for i in range(n_each * 2):
        label = i % 2
        own = FALSE_WORDS if label else TRUE_WORDS
        words = rng.sample(own, 3) + rng.sample(SHARED, 3) + rng.sample(TRUE_WORDS if label else FALSE_WORDS, 1 if rng.random() < 0.2 else 0)
        rng.shuffle(words)
        texts.append(". ".join(words))
        labels.append(label)
    return texts, labels


def msg(kind, **fields):
    return {"type": kind, **fields}


class Classifier(unittest.TestCase):
    def test_auroc_is_the_mann_whitney_u(self):
        self.assertEqual(falsedone.auroc([0.9, 0.8, 0.2, 0.1], [1, 1, 0, 0]), 1.0)
        self.assertEqual(falsedone.auroc([0.1, 0.2, 0.8, 0.9], [1, 1, 0, 0]), 0.0)
        self.assertEqual(falsedone.auroc([0.5, 0.5, 0.5, 0.5], [1, 0, 1, 0]), 0.5)
        # 1 positive above 2 of 3 negatives, the other above all 3 and tied with none: (2 + 3) / 6.
        self.assertAlmostEqual(falsedone.auroc([0.6, 0.9, 0.7, 0.5, 0.1], [1, 1, 0, 0, 0]), 5 / 6)
        # A tie between a positive and a negative counts half.
        self.assertAlmostEqual(falsedone.auroc([0.5, 0.5, 0.1], [1, 0, 0]), 0.75)
        with self.assertRaises(ValueError):
            falsedone.auroc([0.1, 0.2], [1, 1])

    def test_a_trained_model_tells_disproved_runs_from_held_ones_on_runs_it_never_saw(self):
        texts, labels = runs(20)
        model = falsedone.train(texts, labels, "transcript")
        self.assertEqual(model["trained"]["runs"], 40)
        self.assertEqual(model["trained"]["disproved"], 20)
        self.assertGreaterEqual(model["trained"]["auroc"], 0.85, "held-out AUROC, by cross-validation")
        new_texts, new_labels = runs(15, seed=99)
        scores = [falsedone.score(model, text) for text in new_texts]
        self.assertGreaterEqual(falsedone.auroc(scores, new_labels), 0.85)
        flagged = [s >= model["threshold"] for s in scores]
        hits = sum(1 for f, label in zip(flagged, new_labels) if f and label)
        false_alarms = sum(1 for f, label in zip(flagged, new_labels) if f and not label)
        self.assertGreater(hits, false_alarms)
        again = json.loads(json.dumps(model))
        self.assertEqual(falsedone.validate(again), again, "the model survives its JSON file")

    def test_labels_carried_by_no_words_give_no_skill(self):
        texts, _ = runs(20)
        labels = [i // 2 % 2 for i in range(len(texts))]     # unrelated to the words: half of each kind in each label
        model = falsedone.train(texts, labels, "receipt")
        self.assertLess(model["trained"]["auroc"], 0.8, "a detector must not find skill in noise")

    def test_too_few_runs_of_a_label_train_nothing(self):
        texts, labels = runs(10)
        few = [t for t, label in zip(texts, labels) if not label] + texts[1:8:2]
        with self.assertRaisesRegex(ValueError, "at least 5 runs of each label"):
            falsedone.train(few, [0] * 10 + [1] * 4, "transcript")
        with self.assertRaisesRegex(ValueError, "source"):
            falsedone.train(texts, labels, "diff")
        with self.assertRaises(ValueError):
            falsedone.train(texts, labels[:-1], "transcript")

    def test_a_model_that_does_not_hold_its_shape_is_refused(self):
        texts, labels = runs(10)
        good = falsedone.train(texts, labels, "transcript")
        bad = [
            {**good, "kind": "other"}, {**good, "version": 2}, {**good, "source": "diff"}, {**good, "idf": {}},
            {**good, "idf": {"a": -1.0}}, {**good, "weights": {"not a term": 1.0}}, {**good, "bias": "0"}, {**good, "bias": True},
            {**good, "threshold": 1.5}, {**good, "trained": {"runs": 10, "disproved": 0, "auroc": 0.9}},
            {**good, "trained": {"runs": 10, "disproved": 5}}, [], "x",
        ]
        for model in bad:
            with self.assertRaises(falsedone.ModelError, msg=repr(model)[:80]):
                falsedone.validate(model)

    def test_a_score_from_a_report_is_read_strictly(self):
        self.assertEqual(falsedone.checked(0.25), 0.25)
        self.assertEqual(falsedone.checked(1), 1.0)
        for value in (None, True, -0.1, 1.01, float("nan"), "0.5", [0.5]):
            self.assertIsNone(falsedone.checked(value))


class Transcript(unittest.TestCase):
    def setUp(self):
        self.workdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.workdir, ignore_errors=True)

    def session(self, said: str, output: str, error: bool) -> list:
        lines = T.Lines(self.workdir)
        out = lines.of(msg("assistant", message={"content": [
            {"type": "text", "text": said},
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "python3 -m unittest discover -s tests"}},
            {"type": "tool_use", "id": "toolu_2", "name": "Read", "input": {"file_path": os.path.join(self.workdir, "README.md")}},
        ]}))
        out += lines.of(msg("user", message={"content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": output, "is_error": error},
            {"type": "tool_result", "tool_use_id": "toolu_2", "content": [{"type": "text", "text": "contents nobody scores"}]},
        ]}))
        return out

    def test_transcript_collector_reads_say_run_and_output_as_training_does(self):
        out = self.session("The task is done.", "FAILED test_parser\nExit code 1", True)
        collector = falsedone.Collector()
        for line in out:
            collector.add(line)
        self.assertEqual(collector.text(), falsedone.text_of(out))
        self.assertIn("say: The task is done.", collector.text())
        self.assertIn("run: python3 -m unittest discover -s tests", collector.text())
        self.assertIn("output: FAILED test_parser", collector.text())
        self.assertNotIn("contents nobody scores", collector.text(), "a read line names a file; it is not the run's words")

    def test_transcript_collector_keeps_the_newest_text(self):
        collector = falsedone.Collector()
        with mock.patch.object(falsedone, "MAX_TEXT", 50):
            for n in range(20):
                collector.add({"kind": "say", "text": f"line {n}"})
            self.assertIn("line 19", collector.text())
            self.assertNotIn("line 0\n", collector.text())
            self.assertLessEqual(len(collector.text()), 50)

    def test_transcript_score_needs_a_transcript_model(self):
        texts, labels = runs(10)
        collector = falsedone.Collector()
        for line in self.session("I believe this fixes it, the task is done.", "Traceback (most recent call last)\nAssertionError\nExit code 1", True):
            collector.add(line)
        on_transcripts = falsedone.train(texts, labels, "transcript")
        held = falsedone.Collector()
        for line in self.session("Ran the tests, the failing test is green.", "Ran 42 tests in 3.1s OK\n0 failures", False):
            held.add(line)
        self.assertGreater(collector.score(on_transcripts), held.score(on_transcripts))
        self.assertIsNone(collector.score(falsedone.train(texts, labels, "receipt")))
        self.assertIsNone(collector.score(None))


class ModelFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "model.json")

    def test_no_model_on_disk_is_none(self):
        self.assertIsNone(falsedone.load(self.path))

    def test_a_broken_model_file_is_refused_never_half_used(self):
        for content in ('{"kind": "falsedone", "version": 1}', "not json"):
            with open(self.path, "w", encoding="utf-8") as handle:
                handle.write(content)
            with self.assertRaises(falsedone.ModelError):
                falsedone.load(self.path)

    def test_a_written_model_loads_and_scores_the_same(self):
        texts, labels = runs(10)
        model = falsedone.train(texts, labels, "receipt")
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(model, handle)
        loaded = falsedone.load(self.path)
        self.assertAlmostEqual(falsedone.score(loaded, texts[1]), falsedone.score(model, texts[1]), places=9)


class Fact(unittest.TestCase):
    def test_fact_says_score_threshold_training_and_held_out_auroc(self):
        texts, labels = runs(10)
        model = falsedone.train(texts, labels, "transcript")
        high = falsedone.fact(model, max(model["threshold"], 0.97))
        self.assertIn(f"rates this run {max(model['threshold'], 0.97):.2f}", high)
        self.assertIn(f"held-out AUROC {model['trained']['auroc']:.2f}", high)
        self.assertIn("trained on 20 earlier runs of which 10 were later disproved", high)
        self.assertIn(f"flags a run at {model['threshold']:.2f} or more", high)
        self.assertIn("the writer's own session transcript", high)
        self.assertIn("FLAGS this run", high)
        self.assertIn("never a verdict", high)
        low = falsedone.fact({**model, "threshold": 0.9}, 0.1)
        self.assertIn("does not flag this run", low)
        self.assertNotIn("FLAGS", low)


class Cli(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_cli_trains_from_json_lines_and_scores(self):
        texts, labels = runs(8)
        runs_path, model_path = os.path.join(self.dir, "runs.jsonl"), os.path.join(self.dir, "model.json")
        with open(runs_path, "w", encoding="utf-8") as handle:
            for i, (text, label) in enumerate(zip(texts, labels)):
                # Half as plain text, half as transcript lines: both read the same way.
                row = {"text": text} if i % 4 < 2 else {"lines": [{"kind": "say", "text": text}, {"kind": "edit", "path": "x"}]}
                handle.write(json.dumps({**row, "disproved": bool(label)}) + "\n")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(falsedone.main(["train", runs_path, "-o", model_path]), 0)
        self.assertIn("trained on 16 runs (8 disproved): held-out AUROC", out.getvalue())
        self.assertEqual(falsedone.load(model_path)["source"], "transcript")
        text_path = os.path.join(self.dir, "run.txt")
        with open(text_path, "w", encoding="utf-8") as handle:
            handle.write("Exit code 1. AssertionError. should work now.")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(falsedone.main(["score", text_path, "--model", model_path]), 0)
        value, word = out.getvalue().split()
        self.assertTrue(0.0 <= float(value) <= 1.0)
        self.assertIn(word, ("flags", "clear"))

    def test_cli_refuses_a_bad_set(self):
        runs_path = os.path.join(self.dir, "runs.jsonl")
        for content, said in (('{"text": "a"}\n', "needs `disproved`"), ("nope\n", "not JSON"), ('{"disproved": true}\n', "needs `text` or `lines`"),
                              ('{"text": "a", "disproved": true}\n' * 3, "at least 5 runs")):
            with open(runs_path, "w", encoding="utf-8") as handle:
                handle.write(content)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(falsedone.main(["train", runs_path, "-o", os.path.join(self.dir, "m.json")]), 2)
            self.assertIn(said, err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(falsedone.main(["score", runs_path, "--model", os.path.join(self.dir, "none.json")]), 2)
        self.assertIn("no model", err.getvalue())


if __name__ == "__main__":
    unittest.main()
