"""An answered question starts its ticket's next attempt, and when it does not
someone hears of it (docs/how-it-works.md, "A parked run").

Business-neutral: every fixture here is made up."""

import unittest
from datetime import timedelta
from types import SimpleNamespace

import fake_github as fx
from fake_github import NOW

import doctor as doctor_steps
from agentlib import doctor, markers, parking, planner, schedules, sessions


class Close(unittest.TestCase):
    def test_a_close_is_said_as_of_the_tick_so_a_later_state_never_hides_it(self):
        """lab-infra#1447: closed 22:43:25, its run's end written over the card at 22:44:27. Said at the close's own
        time, the store keeps the newer state: the card stood as live work, its question open, for 17 hours."""
        ctx = SimpleNamespace(session=lambda repo, issue: {"id": "ses_x"}, common=lambda repo, issue: {"repo": repo, "issue": issue},
                              issue_url=lambda repo, issue: "https://example.org/7")
        closed = [{"repo": "app", "issue": 7, "at": "2026-12-17T22:43:25Z", "reason": "completed", "by": "bot", "closer": None}]
        feed = {"generated_at": "2026-12-17T22:50:00Z"}
        (event,) = sessions.closed_events(ctx, closed, feed)
        self.assertEqual((event["occurred_at"], event["payload"]["lane"]), ("2026-12-17T22:50:00Z", "done"))
        self.assertEqual(sessions.closed_events(ctx, closed, {**feed, "waiting": [{"repo": "app", "issue": 7}]}), [], "open again: the feed says it")


class Unmoved(unittest.TestCase):
    RUN = 501

    def plan(self, answered=3, by="person", kind="choose", after=(), open_=True, ready=True, closed=None):
        p = planner._Planner.__new__(planner._Planner)
        p.now, p.cfg = NOW, fx.cfg()
        at = NOW - timedelta(hours=10)
        p.parked_lines = [{"repo": "app", "issue": 7, "epoch": "e", "run": self.RUN, "question": 41, "at": at, "attempt": 1}]
        p.run_lines = [{"repo": "app", "issue": 7, "kind": k, "at": at + timedelta(minutes=n + 1), "parked": None} for n, k in enumerate(after)]
        p.questions = parking.parse({"questions": [{"short_id": "Q-41", "run": self.RUN, "state": "answered", "by": by, "option_kind": kind,
                                                    "at": markers.iso(NOW - timedelta(hours=answered))}]})
        p.parked_line = lambda *a: p.parked_lines[0]
        p.open_issues = {"app": {7: {"number": 7, "labels": [{"name": "agent-ready"}] if ready else []}} if open_ else {}}
        return [e["why"] for e in p.answers_unmoved(closed)]

    def test_what_counts_as_moving(self):
        ended = lambda hours: [{"repo": "app", "issue": 7, "at": markers.iso(NOW - timedelta(hours=hours))}]
        self.assertEqual(self.plan(), ["no attempt has started"])
        self.assertEqual(self.plan(after=("start",)), [], "an attempt started")
        self.assertEqual(self.plan(after=("start", "refund", "start", "refund")), ["2 attempt(s) since stopped before the model started"])
        self.assertEqual(self.plan(ready=False), ["its start label is off"])
        self.assertEqual(self.plan(open_=False, closed=ended(9)), ["its ticket was closed before the answer"])
        self.assertEqual(self.plan(open_=False, closed=ended(1)), [], "closed after the answer: that is moving")
        self.assertEqual(self.plan(open_=False), [], "its close was not read: nothing is claimed")
        self.assertEqual(self.plan(by="lead", kind="decline"), [], "a decline is the lead's to follow")
        self.assertEqual(self.plan(answered=24 * 8), [], "a week back at most")

    def test_the_doctor_says_so_after_an_hour(self):
        def found(*hours):
            return doctor.check_answers_unmoved({"taken_at": doctor.iso(NOW), "control_repo": "agents", "schedule_filing": {"answers_unmoved": [
                {"card": f"app#{n}", "question": f"Q-{n}", "at": doctor.iso(NOW - timedelta(hours=h)), "by": "person", "why": "no attempt has started"}
                for n, h in enumerate(hours, 7)]}})
        (late,) = found(17, 0.5, 2)
        self.assertEqual((late.severity, late.lane, late.facts), ("block", "coordinator", {"cards": ["app#7", "app#9"]}))
        self.assertIn("2 answered questions whose ticket has not moved since, the oldest 17 h ago", late.title)
        self.assertEqual(found(0.9), [])
        self.assertEqual(doctor.check_answers_unmoved({"taken_at": doctor.iso(NOW), "schedule_filing": {"answers_unmoved": None}}), [], "not read")

    def test_it_is_on_every_list(self):
        self.assertIn(("answers_unmoved", doctor.check_answers_unmoved), doctor.CHECKS)
        self.assertIn("answers_unmoved", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("answers_unmoved", schedules.DOCTOR_CHECKS)
        self.assertIn(("early_deaths", doctor.check_early_deaths), doctor.CHECKS)
        self.assertIn("early_deaths", schedules.DOCTOR_CHECKS)


class EarlyDeaths(unittest.TestCase):
    """22 runs on 10 tickets died one way on 2026-12-18, each in silence."""

    def found(self, *errors):
        return doctor.check_early_deaths({"control_repo": "agents", "early_deaths": [
            {"run": f"https://example.org/{n}", "title": f"work app#{n} new a3", "at": "2026-12-18T18:00:00Z", "error": error} for n, error in enumerate(errors, 1)]})

    def test_three_alike_in_a_day_are_one_alarm(self):
        same = [f"app#{n}: the archive {n}{'ab' * 8} of run {n}00 cannot be read" for n in range(1, 4)]
        (alarm,) = self.found(*same, "GitHub answered 502", "GitHub answered 503")
        self.assertEqual((alarm.severity, alarm.lane), ("block", "coordinator"))
        self.assertIn("3 work runs on 3 tickets died the same way before their model started", alarm.title)
        self.assertIn("app#1, app#2, app#3", alarm.ticket_body)
        self.assertEqual(alarm.key, self.found(*same[::-1], same[0])[0].key, "the same error is the same ticket, however many")
        self.assertEqual(self.found(*same[:2]), [])
        self.assertEqual(doctor.check_early_deaths({"early_deaths": None}), [], "not read: nothing is claimed")

    def test_only_a_failed_prepare_job_is_read(self):
        class GitHub:
            def paginate(self, path, params=None, key=None, max_pages=1):
                if path.endswith("/work.yml/runs"):
                    return [{"id": n, "html_url": f"u{n}", "display_title": f"work app#{n} new a1", "created_at": "2026-12-18T18:00:00Z"} for n in (1, 2)]
                if path.endswith("/jobs"):
                    name = "Prepare" if "/1/" in path else "Agent"
                    return [{"id": 9, "name": name, "conclusion": "failure"}]
                return [{"annotation_level": "failure", "message": "Process completed with exit code 1."}, {"annotation_level": "failure", "message": "no binding"}]
        steps = doctor_steps.Collector(GitHub(), "acme", [], NOW, control_repo="control")
        self.assertEqual([(d["title"], d["error"]) for d in steps.early_deaths()], [("work app#1 new a1", "no binding")])


class SameError(unittest.TestCase):
    """47 reviews of 6 pull requests failed on one line on 23 and 24 December 2026, over 19 hours, each in silence."""

    LINE = "503 the Plane ledger is read from the session store only, and there is no copy of it here to read (not_fetched)"

    def found(self, *errors):
        return doctor.check_same_error({"control_repo": "agents", "same_errors": [
            {"run": f"https://example.org/{n}", "workflow": "review.yml" if n % 2 else "work.yml", "title": f"review app#{n}", "at": "2026-12-24T03:11:00Z", "error": error}
            for n, error in enumerate(errors, 1)]})

    def test_five_alike_in_any_workflows_are_one_alarm(self):
        (alarm,) = self.found(*[self.LINE] * 5, "another", "another")
        self.assertEqual((alarm.severity, alarm.lane, alarm.repo), ("block", "coordinator", "agents"))
        self.assertIn("5 runs of review.yml, work.yml failed on the same line in 3 hours", alarm.title)
        self.assertIn(self.LINE, alarm.ticket_body)
        self.assertEqual([f.key for f in self.found(*[self.LINE] * 9)], [alarm.key], "one ticket, however many")
        self.assertEqual(self.found(*[self.LINE] * 4), [])
        self.assertEqual(doctor.check_same_error({"same_errors": None}), [], "not read: nothing is claimed")

    def test_it_is_on_every_list(self):
        self.assertIn(("same_error", doctor.check_same_error), doctor.CHECKS)
        self.assertIn("same_error", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("same_error", schedules.DOCTOR_CHECKS)
        self.assertEqual(doctor.DATA_CHECKS["same_error"], "same_errors")

    def test_only_the_engines_own_failed_runs_of_three_hours_are_read(self):
        def run(n, hours, event="workflow_dispatch", conclusion="failure"):
            at = doctor.iso(NOW - timedelta(hours=hours))
            return {"id": n, "html_url": f"u{n}", "path": ".github/workflows/review.yml", "display_title": f"review {n}", "status": "completed", "event": event,
                    "conclusion": conclusion, "created_at": at, "updated_at": at}

        class GitHub:
            def paginate(self, path, params=None, key=None, max_pages=1):
                if path.endswith("/actions/runs"):
                    return [run(1, 1), run(2, 4), run(3, 1, event="pull_request"), run(4, 1, conclusion="success"), run(5, 2, event="schedule")]
                if path.endswith("/jobs"):
                    return [{"id": 9, "name": "Review", "conclusion": "failure"}, {"id": 10, "name": "Wake", "conclusion": "success"}]
                return [{"annotation_level": "warning", "message": "slow"}, {"annotation_level": "failure", "message": "first"},
                        {"annotation_level": "failure", "message": "the last"}, {"annotation_level": "failure", "message": "Process completed with exit code 1."}]
        steps = doctor_steps.Collector(GitHub(), "acme", [], NOW, control_repo="control")
        self.assertEqual([(d["run"], d["workflow"], d["error"]) for d in steps.same_errors()], [("u1", "review.yml", "the last"), ("u5", "review.yml", "the last")])


if __name__ == "__main__":
    unittest.main()
