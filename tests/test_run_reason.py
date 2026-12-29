"""Why a scheduled job's last run failed (agentlib/runreason.py): one line the
engine makes from the run's own record, never a log's words."""

import unittest

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import quiet, runreason, schedcatalog


def jobs(name, step, conclusion="failure"):
    return [{"name": "Prepare", "conclusion": "success", "steps": []},
            {"name": name, "conclusion": conclusion, "id": 7, "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": conclusion}]}]


class Reason(unittest.TestCase):
    def test_the_failures_of_2026_12_14_to_17(self):
        self.assertEqual(runreason.reason(jobs("Observe the lab", "Get the lab's numbers"),
                                          ["An error occurred trying to start process '/usr/bin/bash' ... Argument list too long"]),
                         ("observe", "Failed at “Get the lab's numbers” in Observe the lab: an input was too large for the runner."))
        self.assertEqual(runreason.reason(jobs("Prepare", "Check that the planner started this run"),
                                          ["the start could not be checked (403 API rate limit exceeded for installation. ...)"])[1],
                         "Failed at “Check that the planner started this run” in Prepare: GitHub's allowance ran out.")
        self.assertEqual(runreason.reason(jobs("File the digest and the tickets", "File the digest and the tickets"),
                                          ["The run's model did not answer (stopped at the run's token limit: 2,068,292 tokens ...)"]),
                         ("file", "Failed at “File the digest and the tickets” in File the digest and the tickets: the model stopped at the run's token limit."))

    def test_nothing_of_an_error_line_reaches_the_reason(self):
        secret = "ghp_" + "A" * 36
        job, line = runreason.reason(jobs("Model", "Run <b>@someone</b>‮"), [f"token {secret} leaked, see https://evil.example"])
        self.assertEqual(job, "model")
        for leaked in (secret, "evil", "@", "<", "‮", "leaked"):
            self.assertNotIn(leaked, line)
        self.assertTrue(line.endswith("an error the engine has no words for."))
        self.assertLessEqual(len(runreason.reason(jobs("Model", "x" * 500), [])[1]), runreason.MAX_CHARS)

    def test_how_it_ended_says_it_when_no_line_does(self):
        self.assertTrue(runreason.reason(jobs("Model", "Run the model", "timed_out"), [])[1].endswith("it ran out of its time."))
        self.assertTrue(runreason.reason(jobs("Model", "Run the model", "cancelled"), [])[1].endswith("it was cancelled."))
        self.assertEqual(runreason.reason([{"name": "Model", "conclusion": "success", "steps": []}], []), (None, None))

    def test_a_model_that_did_not_answer_says_so_in_the_engines_words(self):
        words = quiet.failed_words({"model": "hive", "route": "lab", "status": "timeout"})
        self.assertEqual(runreason.model_reason(words), "The model did not answer: hive (the lab's model) did not answer in time.")

    def test_it_reaches_the_catalog_for_a_failed_run_only(self):
        entry = {"last_run_at": "2026-12-17T12:00:00Z", "last_outcome": "failed", "last_words": "failed",
                 "last_reason": "Failed at “Run” in Model: it was cancelled.", "last_failed_step": "model"}
        self.assertEqual({k: schedcatalog._last_run(entry).get(k) for k in ("reason", "failed_step")},
                         {"reason": "Failed at “Run” in Model: it was cancelled.", "failed_step": "model"})
        ok = schedcatalog._last_run(dict(entry, last_outcome="success"))
        self.assertNotIn("reason", ok)
        self.assertNotIn("failed_step", schedcatalog._last_run(dict(entry, last_failed_step="something")))


if __name__ == "__main__":
    unittest.main()
