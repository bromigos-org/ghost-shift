"""The shift doctor's `failing_schedules` check (docs/shift-doctor.md): a
scheduled job whose newest runs all failed is filed with its cause, the
failed job and step and its error lines, so the card that says "the shift
doctor finds the cause and files the fix" is true. And the two causes found
on 2026-12-16: the quality scores fit in one environment variable, and a
scheduled job's run weighs its cache reads. No network."""

import inspect
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import doctor as doctor_script
from agentlib import doctor

import schedule

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)


def run(n, conclusion="failure"):
    return {"id": 1000 + n, "created_at": doctor.iso(NOW - timedelta(hours=n)), "status": "completed", "conclusion": conclusion,
            "url": f"https://example.invalid/runs/{1000 + n}"}


def health(runs, cause=None):
    item = {"id": "model-costs", "runs": runs}
    if cause is not None:
        item["cause"] = cause
    return {"schedule_health": {"schedules": [item]}, "control_repo": "agent-control", "taken_at": doctor.iso(NOW)}


CAUSE = {"run": "https://example.invalid/runs/1001", "job": "Observe the lab", "step": "Run the doctor's observe",
         "errors": ["An error occurred trying to start process '/usr/bin/bash'. Argument list too long"]}


class FailingSchedules(unittest.TestCase):
    def test_a_job_failing_every_run_is_filed_with_its_cause(self):
        (found,) = doctor.check_failing_schedules(health([run(1), run(2), run(3), run(4)], CAUSE))
        self.assertEqual((found.check, found.severity, found.action, found.repo), ("failing_schedules", "block", "ticket", "agent-control"))
        self.assertIn("failed its last 4 runs, at Observe the lab / Run the doctor's observe: An error occurred", found.summary)
        self.assertIn("Argument list too long", found.ticket_body)
        self.assertEqual(found.facts["job"], "model-costs")
        self.assertEqual(found.ticket_title, "Fix the scheduled job model-costs: it fails every run")

    def test_the_cause_is_the_fingerprint_without_its_numbers(self):
        one = doctor.check_failing_schedules(health([run(1), run(2), run(3)], CAUSE))[0]
        other = doctor.check_failing_schedules(health([run(1), run(2), run(3)], dict(CAUSE, errors=["Argument list too long at 1234"])))[0]
        self.assertNotEqual(one.facts, other.facts)
        same = doctor.check_failing_schedules(health([run(1), run(2), run(3)], dict(CAUSE, errors=[CAUSE["errors"][0] + " 99"])))[0]
        self.assertEqual(same.facts["job"], one.facts["job"])

    def test_nothing_without_a_cause_read(self):
        self.assertEqual(doctor.check_failing_schedules(health([run(1), run(2), run(3)])), [])
        self.assertEqual(doctor.check_failing_schedules({"taken_at": doctor.iso(NOW)}), [])

    LONG = "this run could not file everything: 1 missing: the digest's own issue (422 body is too long)"

    def causes(self, runs, job="File the digest and the tickets", errors=(LONG,), notes=True, unposted=False):
        """What the collector keeps of these runs, whose newest failed in `job`, or (`unposted`) in the job after a filing that ended well."""
        one = doctor_script.Collector.__new__(doctor_script.Collector)
        one.org, one.engine, item = "example-org", mock.Mock(), {"id": "security-nightly", "runs": runs}
        one.engine.paginate.return_value = [{"id": 5, "name": "Prepare", "conclusion": "success"}, {"id": 6, "name": job, "conclusion": "success" if unposted else "failure"}]
        if unposted:
            one.engine.paginate.return_value.append({"id": 7, "name": doctor.UNFILED_JOB, "conclusion": "failure"})
        said = {"step": "File", "text": "", "notes": [{"annotation_level": "failure", "message": e} for e in errors] if notes else None}
        with mock.patch.object(one, "unread", return_value=False), mock.patch.object(one, "attempt", lambda _what, fetch, _default=None: fetch()), \
                mock.patch.object(one, "said", return_value=said):
            one.failing_causes("agent-control", [item])
        return item

    def test_the_first_run_that_could_not_file_is_a_ticket(self):
        """2026-12-23: the nightly scan found hundreds and could file none; three nights would have passed first."""
        item = self.causes([run(1), run(25, "success")], unposted=True)
        self.assertIs(item["cause"]["filing"], True)
        (found,) = doctor.check_failing_schedules({"schedule_health": {"schedules": [item]}, "control_repo": "agent-control"})
        self.assertEqual((found.key, found.action), ("failing_schedules:security-nightly", "ticket"))
        self.assertEqual(found.ticket_title, "Fix the scheduled job security-nightly: it could not file what it found")
        self.assertIn("ran and could not file all it found: this run could not file everything", found.summary)
        self.assertIn("start the job again by hand", found.ticket_body)
        self.assertNotIn("runs in a row", found.summary)

    def test_one_failure_of_another_kind_still_waits_for_three(self):
        self.assertNotIn("cause", self.causes([run(1), run(25)], job="Prepare"))
        self.assertNotIn("cause", self.causes([run(1, "success"), run(2)]), "a later run went well")
        self.assertNotIn("cause", self.causes([run(1)], errors=["The run's model did not answer (it stopped): digest #7 is filed as failed"]), "all there was is filed")
        self.assertIn("cause", self.causes([run(1)], errors=["The run's model did not answer (it stopped): x", self.LONG], unposted=True))
        self.assertIs(self.causes([run(1)], errors=["repos/x/issues: 502 Server Error"])["cause"]["filing"], True, "the filing job ended early")
        self.assertNotIn("cause", self.causes([run(1)], notes=False), "why it failed is not known")
        three = self.causes([run(1), run(2), run(3)], job="Prepare")
        self.assertNotIn("filing", three["cause"])

    def test_the_jobs_name_is_the_workflows(self):
        import os
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(schedule.__file__))), ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn(f"\n  file:\n    name: {doctor.FILING_JOB}\n", text)
        self.assertIn(f"\n  unfiled:\n    name: {doctor.UNFILED_JOB}\n    needs: [prepare, file]\n", text)

    LIMIT = "The job running on runner lane-1 has exceeded the maximum execution time of 30 minutes."

    def cut_causes(self, *runs):
        """What the collector keeps when each run is (its conclusion, what its cancelled Model job said; None: it has no jobs)."""
        rows = [run(n, conclusion) for n, (conclusion, _said) in enumerate(runs, 1)]
        said = {row["id"]: words for row, (_conclusion, words) in zip(rows, runs)}
        one = doctor_script.Collector.__new__(doctor_script.Collector)
        one.org, one.engine, item = "example-org", mock.Mock(), {"id": "experiments", "runs": rows}

        def jobs(path, *_args, **_named):
            words = said[int(path.split("/")[-2])]
            return [] if words is None else [{"id": int(path.split("/")[-2]), "name": "Model", "conclusion": "cancelled", "steps": [{"name": "Run the model", "conclusion": "cancelled"}]},
                                             {"id": 9, "name": doctor.FILING_JOB, "conclusion": "failure"}]
        one.engine.paginate.side_effect = jobs
        with mock.patch.object(one, "unread", return_value=False), mock.patch.object(one, "attempt", lambda _what, fetch, _default=None: fetch()), \
                mock.patch.object(one, "said", side_effect=lambda _control, r, _job, *_a, **_n: {"step": "Run the model", "text": "", "notes": [
                    {"annotation_level": "failure", "message": said[r["id"]]}]}):
            one.failing_causes("agent-control", [item])
        return item

    def found(self, item):
        return doctor.check_failing_schedules({"schedule_health": {"schedules": [item]}, "control_repo": "agent-control", "taken_at": doctor.iso(NOW)})

    def test_runs_stopped_at_their_time_limit_are_failed_ones(self):
        """2026-12-26 and 27: `experiments` was stopped at 30 minutes five times in a row, GitHub said `cancelled`, and nobody heard."""
        (found,) = self.found(self.cut_causes(*[("cancelled", self.LIMIT)] * 3))
        self.assertIn("failed its last 3 runs, at Model / Run the model: The job running on runner lane-1 has exceeded the maximum execution time", found.summary)
        (found,) = self.found(self.cut_causes(("cancelled", self.LIMIT), ("failure", ""), ("failure", ""), ("success", "")))
        self.assertIn("failed its last 3 runs, at Model", found.summary, "a cut run goes on with the count")
        self.assertEqual(self.found(self.cut_causes(("cancelled", self.LIMIT), ("cancelled", self.LIMIT), ("success", ""))), [])

    def test_a_run_that_never_started_or_a_person_ended_is_passed_over(self):
        (found,) = self.found(self.cut_causes(("cancelled", self.LIMIT), ("cancelled", None), ("cancelled", "The operation was canceled."), *[("cancelled", self.LIMIT)] * 2))
        self.assertIn("failed its last 3 runs", found.summary)
        self.assertEqual(self.found(self.cut_causes(*[("cancelled", None)] * 8)), [])
        self.assertEqual(self.found(self.cut_causes(("success", ""), *[("cancelled", self.LIMIT)] * 5)), [], "the newest run ended well")

    def test_it_runs_with_the_other_checks(self):
        self.assertIn(("failing_schedules", doctor.check_failing_schedules), doctor.CHECKS)


class Causes(unittest.TestCase):
    def test_the_scores_fit_one_environment_variable(self):
        self.assertLess(len("TRACE_SCORES=") + schedule.MAX_TRACE_SCORES_TEXT, 128 * 1024, "Linux's MAX_ARG_STRLEN")

    def test_a_scheduled_run_weighs_its_cache_reads(self):
        self.assertIn('cached_input_weight=cfg.limit("cached_input_weight")', inspect.getsource(schedule))


if __name__ == "__main__":
    unittest.main()
