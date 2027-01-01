"""A doctor's ticket closes itself when its check passes again
(agentlib/doctor.py `track_clearing`, agentlib/doctorclose.py;
docs/shift-doctor.md, "Tickets close when fixed"). The pipeline audit of
2026-12-09 found doctor findings fixed and their tickets left open: nothing
closed a ticket when its finding cleared."""

import ast
import inspect
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, ORG

import schedule
from agentlib import doctor, doctorclose, homes
from agentlib.forgeread import ForgeError
from agentlib.github import GitHubError
from test_homes import registry


def finding(key="ci_gap:brodec", check="ci_gap", facts=None):
    return doctor.Finding(key, check, "slow", "brodec: checks run after merge only", "x", [], "ticket", "brodec", facts or {"a": 1})


def state_with_ticket(f=None, ticket=f"{ORG}/brodec#554"):
    f = f or finding()
    return {"schema": 1, "findings": {f.key: {"fingerprint": f.fingerprint, "ticket": ticket, "action": "ticket", "repo": f.repo,
                                               "title": f.title, "check": f.check, "first_seen": "2026-11-20T00:00:00Z"}}}


def step(previous, findings, now, ran=None):
    state, _changes = doctor.update_state(previous, findings, now)
    doctor.track_clearing(previous, state, findings, {"ci_gap"} if ran is None else ran, now)
    return state


class Clearing(unittest.TestCase):
    def test_two_clean_runs_without_the_finding_close_its_ticket(self):
        s0 = state_with_ticket()
        s1 = step(s0, [], NOW)
        self.assertEqual(s1["clearing"]["ci_gap:brodec"]["passes"], 1)
        self.assertEqual(doctor.due_to_close(s1), [], "one pass is not enough: a flapping check would churn")
        s2 = step(s1, [], NOW + timedelta(hours=1))
        due = doctor.due_to_close(s2)
        self.assertEqual([d["key"] for d in due], ["ci_gap:brodec"])
        self.assertEqual(due[0]["ticket"], f"{ORG}/brodec#554")
        self.assertEqual(due[0]["check"], "ci_gap")

    def test_a_run_where_the_check_did_not_run_cleanly_neither_counts_nor_resets(self):
        s1 = step(state_with_ticket(), [], NOW)
        s2 = step(s1, [], NOW + timedelta(hours=1), ran=set())
        self.assertEqual(s2["clearing"]["ci_gap:brodec"]["passes"], 1)
        s3 = step(s2, [], NOW + timedelta(hours=2))
        self.assertEqual(len(doctor.due_to_close(s3)), 1)

    def test_a_finding_that_comes_back_with_the_same_facts_takes_its_ticket_back(self):
        f = finding()
        s1 = step(state_with_ticket(f), [], NOW)
        s2 = step(s1, [f], NOW + timedelta(hours=1))
        self.assertNotIn("clearing", s2)
        self.assertEqual(s2["findings"][f.key]["ticket"], f"{ORG}/brodec#554", "no second ticket for the same facts")

    def test_a_finding_back_with_other_facts_is_filed_again(self):
        s1 = step(state_with_ticket(), [], NOW)
        s2 = step(s1, [finding(facts={"a": 2})], NOW + timedelta(hours=1))
        self.assertNotIn("clearing", s2)
        self.assertNotIn("ticket", s2["findings"]["ci_gap:brodec"])

    def test_only_ticketed_findings_are_tracked(self):
        s0 = state_with_ticket()
        s0["findings"]["ci_gap:brodec"].pop("ticket")
        self.assertNotIn("clearing", step(s0, [], NOW))
        s0 = state_with_ticket()
        s0["findings"]["ci_gap:brodec"]["action"] = "open_pr"  # a media re-shoot's pull request is never closed here
        self.assertNotIn("clearing", step(s0, [], NOW))

    def test_an_entry_written_before_the_check_was_kept_names_it_by_its_key(self):
        s0 = state_with_ticket()
        s0["findings"]["ci_gap:brodec"].pop("check")
        self.assertEqual(step(s0, [], NOW)["clearing"]["ci_gap:brodec"]["check"], "ci_gap")

    def test_a_clearing_that_never_passes_is_let_go_after_its_days(self):
        s1 = step(state_with_ticket(), [], NOW, ran=set())
        s2 = step(s1, [], NOW + timedelta(days=doctor.CLEARING_DAYS + 1), ran=set())
        self.assertNotIn("clearing", s2)

    def test_the_state_round_trips_through_the_issue(self):
        s1 = step(state_with_ticket(), [], NOW)
        body = doctor.render_issue(s1, [], "act", "https://x", [])
        self.assertEqual(doctor.read_state(body)["clearing"], s1["clearing"])


class ChecksThatRan(unittest.TestCase):
    def test_a_broken_check_and_lab_checks_without_the_lab_do_not_count(self):
        ran = doctor.checks_that_ran({}, None, ["check `ci_gap` failed: KeyError: x"])
        self.assertNotIn("ci_gap", ran)
        self.assertNotIn("argo", ran)
        self.assertIn("stalled_pulls", ran)
        self.assertNotIn("media", ran, "an opt-in check runs only when listed")

    def test_lab_checks_count_when_every_lab_query_answered(self):
        lab = {"results": {"x": {"status": "ok"}}}
        self.assertIn("argo", doctor.checks_that_ran({}, lab, []))
        self.assertNotIn("argo", doctor.checks_that_ran({}, lab, ["lab queries up gave no answer"]))

    def test_a_doctor_of_named_checks_counts_only_those(self):
        self.assertEqual(doctor.checks_that_ran({"checks": ["stalled_pulls", "nope"]}, None, []), {"stalled_pulls"})

    def test_lab_checks_are_the_checks_that_read_the_lab(self):
        found = []
        for name, check in doctor.CHECKS:
            fn = getattr(check, "func", check)
            node = ast.parse(inspect.getsource(fn).lstrip()).body[0]
            arg = node.args.args[1].arg if len(node.args.args) > 1 else None
            if any(isinstance(x, ast.Name) and x.id == arg for x in ast.walk(node)):
                found.append(name)
        # `lab_read` reads it only to say it is missing: it must run while the lab is unread.
        self.assertEqual(sorted(n for n in found if n not in doctor.LAB_BLIND_CHECKS), sorted(doctor.LAB_CHECKS))


class FakeGH:
    def __init__(self, issues=None, runs=None, closed=()):
        self._issues, self._runs, self.closed_already = issues or {}, runs or {}, set(closed)
        self.comments, self.closed, self.reads = [], [], []

    def org_repos(self, org):
        return [{"name": "brodec", "private": True, "archived": False}, {"name": "app", "private": True, "archived": False}]

    def issues(self, owner, name, labels=None, state="open", since=None):
        self.reads.append(("issues", name, labels))
        return self._issues.get(name, [])

    def branch_runs(self, owner, name, branch):
        self.reads.append(("runs", name, branch))
        return self._runs.get((name, branch), [])

    def get(self, path, **query):
        assert path.endswith("/actions/workflows"), path
        return {"workflows": [{"id": n, "name": name} for n, name in enumerate(sorted({r["name"] for runs in self._runs.values() for r in runs}), 1)]}

    # What the closes ask the lab forge alone.
    def workflow_paths(self, owner, name, ref):
        raise AssertionError(f"GitHub was asked for {name}'s workflows")

    def files_many(self, owner, name, ref, paths):
        raise AssertionError(f"GitHub was asked for {name}/{paths}")

    def runs_list(self, owner, name, **query):
        raise AssertionError(f"GitHub was asked for {name}'s runs by {query}")

    def issue(self, owner, name, number):
        return {"number": number, "state": "closed" if (name, number) in self.closed_already else "open"}

    def comment(self, owner, name, number, body):
        self.comments.append((name, number, body))
        return {}

    def close_issue(self, owner, name, number, reason="completed"):
        self.closed.append((name, number, reason))
        return {}


class Sched:
    name = "Shift doctor"
    id = "shift-doctor"


class FileDoctor(unittest.TestCase):
    def test_closes_with_a_comment_and_drops_the_entry(self):
        s2 = step(step(state_with_ticket(), [], NOW), [], NOW + timedelta(hours=1))
        plan = {"closes": [{**d, "repo": "brodec", "number": 554} for d in doctor.due_to_close(s2)]}
        gh, notes = FakeGH(), []
        with mock.patch.object(schedule, "GitHub", lambda *a, **k: gh), mock.patch.dict(os.environ, {"WRITE_TOKEN": "t"}):
            done = schedule.close_doctor_tickets(fx.cfg(), Sched, plan, s2, notes)
        self.assertEqual(gh.closed, [("brodec", 554, "completed")])
        self.assertIn("`ci_gap` passed again on 2 runs in a row", gh.comments[0][2])
        self.assertIn("files it again", gh.comments[0][2])
        self.assertNotIn("clearing", s2)
        self.assertEqual(len(done), 1)

    def test_a_ticket_closed_already_is_left_alone_and_a_refusal_stays_for_next_run(self):
        s2 = step(step(state_with_ticket(), [], NOW), [], NOW + timedelta(hours=1))
        plan = {"closes": [{**d, "repo": "brodec", "number": 554} for d in doctor.due_to_close(s2)]}
        gh = FakeGH(closed=[("brodec", 554)])
        with mock.patch.object(schedule, "GitHub", lambda *a, **k: gh), mock.patch.dict(os.environ, {"WRITE_TOKEN": "t"}):
            done = schedule.close_doctor_tickets(fx.cfg(), Sched, plan, s2, [])
        self.assertEqual((gh.closed, gh.comments), ([], []))
        self.assertIn("closed already", done[0])

        s2 = step(step(state_with_ticket(), [], NOW), [], NOW + timedelta(hours=1))

        class Refusing(FakeGH):
            def comment(self, *a):
                raise GitHubError(403, "POST", "x", "no")
        notes = []
        with mock.patch.object(schedule, "GitHub", lambda *a, **k: Refusing()), mock.patch.dict(os.environ, {"WRITE_TOKEN": "t"}):
            self.assertEqual(schedule.close_doctor_tickets(fx.cfg(), Sched, plan, s2, notes), [])
        self.assertIn("ci_gap:brodec", s2["clearing"])
        self.assertIn("403", notes[0])

    def test_no_token_closes_nothing_and_says_so(self):
        notes = []
        with mock.patch.dict(os.environ, {"WRITE_TOKEN": ""}):
            self.assertEqual(schedule.close_doctor_tickets(fx.cfg(), Sched, {"closes": [{"key": "k"}]}, {}, notes), [])
        self.assertIn("no write token", notes[0])

    def test_a_ref_outside_the_organisation_is_not_a_ticket_here(self):
        self.assertEqual(doctorclose.ticket_ref(ORG, f"{ORG}/brodec#554"), ("brodec", 554))
        self.assertIsNone(doctorclose.ticket_ref(ORG, "other/brodec#554"))
        self.assertIsNone(doctorclose.ticket_ref(ORG, "brodec#554"))


FOOTER = "\n\n---\nFiled by the scheduled job \"CI doctor\" on 2026-11-26. An agent starts on it automatically."


def ci_issue(number=7, title="CI: tests fails on main: a flaky clock", user=BOT, created="2026-11-26T10:00:00Z", body=FOOTER):
    return {"number": number, "title": title, "user": {"login": user}, "body": body, "created_at": created, "state": "open"}


def run(conclusion, created, name="tests", event="push"):
    return {"name": name, "status": "completed", "conclusion": conclusion, "created_at": created, "event": event,
            "html_url": f"https://github.com/acme/brodec/actions/runs/{created[-9:-1]}"}


class CIDoctor(unittest.TestCase):
    def test_the_jobs_own_ticket_is_recognised(self):
        self.assertEqual(doctorclose.ci_ticket(ci_issue(), "CI doctor", BOT), ("tests", "main"))
        self.assertIsNone(doctorclose.ci_ticket(ci_issue(user="someone"), "CI doctor", BOT), "a person's ticket")
        self.assertIsNone(doctorclose.ci_ticket(ci_issue(body="x"), "CI doctor", BOT), "another job's ticket")
        self.assertIsNone(doctorclose.ci_ticket(ci_issue(title="Fix the tests"), "CI doctor", BOT))
        self.assertIsNone(doctorclose.ci_ticket({**ci_issue(), "pull_request": {}}, "CI doctor", BOT))

    def test_two_successes_since_the_ticket_close_it_and_a_failure_does_not(self):
        issue = ci_issue()
        self.assertEqual(len(doctorclose.ci_passed(issue, "tests", [run("success", "2026-11-27T10:00:00Z"), run("success", "2026-11-27T09:00:00Z")])), 2)
        self.assertEqual(doctorclose.ci_passed(issue, "tests", [run("success", "2026-11-27T10:00:00Z")]), [], "one pass is not enough")
        self.assertEqual(doctorclose.ci_passed(issue, "tests", [run("success", "2026-11-27T10:00:00Z"), run("failure", "2026-11-27T09:00:00Z")]), [])
        self.assertEqual(doctorclose.ci_passed(issue, "tests", [run("success", "2026-11-27T10:00:00Z"), run("success", "2026-11-25T09:00:00Z")]), [],
                         "a pass from before the ticket says nothing")
        self.assertEqual(len(doctorclose.ci_passed(issue, "tests", [run("success", "2026-11-27T10:00:00Z"), run("cancelled", "2026-11-27T09:30:00Z"),
                                                                    run("success", "2026-11-27T09:00:00Z")])), 2, "a cancelled run says nothing")
        self.assertEqual(doctorclose.ci_passed(issue, "tests", [run("success", "2026-11-27T10:00:00Z", name="lint"),
                                                                run("success", "2026-11-27T09:00:00Z", name="lint")]), [], "another workflow")

    def test_plan_and_file_close_the_passing_ticket(self):
        passing, failing = ci_issue(7), ci_issue(8, title="CI: build fails on main: a missing file")
        gh = FakeGH(issues={"brodec": [passing, failing]},
                    runs={("brodec", "main"): [dict(run("success", at), workflow_id=2) for at in ("2026-11-27T10:00:00Z", "2026-11-27T09:00:00Z")] + [
                                               run("failure", "2026-11-27T10:00:00Z", name="build"), run("success", "2026-11-27T08:00:00Z", name="build")]})

        class CI:
            name, id, visibility = "CI doctor", "ci-doctor", "any"
            allows_repo = staticmethod(lambda name: name != "left-out")
        notes = []
        with mock.patch.object(schedule.runtime, "github_from_env", lambda *_: gh), mock.patch.dict(os.environ, {"TARGETS": ""}):
            closes = schedule.ci_doctor_closes(fx.cfg(), CI, notes)
        self.assertEqual([(c["repo"], c["number"], c["workflow"]) for c in closes], [("brodec", 7, "tests")])
        self.assertEqual(notes, [])
        self.assertNotIn(("runs", "app", "main"), gh.reads, "no runs read where the job has no open ticket")
        with mock.patch.object(schedule, "GitHub", lambda *a, **k: gh), mock.patch.dict(os.environ, {"WRITE_TOKEN": "t"}):
            lines = schedule.close_ci_tickets(fx.cfg(), CI, {"closes": closes})
        self.assertEqual(gh.closed, [("brodec", 7, "completed")])
        self.assertIn("`tests` passes on `main` again: its last 2 runs succeeded", gh.comments[0][2])
        self.assertIn("closed acme/brodec#7", lines[0])

    def test_a_weekly_workflow_under_a_days_other_runs_is_read_by_itself(self):
        weekly = [dict(run("success", at, name="weekly"), event="schedule", workflow_id=5) for at in ("2026-12-14T09:00:00Z", "2026-12-07T09:00:00Z")]
        listed = [run("success", f"2026-12-20T{n:02}:00:00Z", name="tests") for n in range(20)]
        asked = []

        class GH:
            workflows = [{"id": 5, "name": "weekly"}]

            def get(self, path, **query):
                asked.append(path)
                if path.endswith("/actions/workflows"):
                    return {"workflows": self.workflows}
                return {"workflow_runs": [r for r in weekly if r["event"] == query["event"] and query.get("status") in (None, r["conclusion"], r["status"])][:query["per_page"]]}
        issue = ci_issue(7, title="CI: weekly fails on main: no disk")
        self.assertEqual(len(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", listed)), 2)
        weekly.insert(0, dict(run("failure", "2026-12-21T09:00:00Z", name="weekly"), event="schedule", workflow_id=5))
        self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", listed), [], "a newer failure, whatever number of skipped runs lies over it")
        for status, conclusion in (("in_progress", None), ("queued", None), ("completed", "cancelled")):
            again = dict(weekly[0], status=status, conclusion=conclusion, run_attempt=2)
            weekly[0] = again
            self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", listed), [], f"the failed run, started again and {status}")
            self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", weekly), [], "seen among the newest too")
        weekly[0] = dict(weekly[0], status="in_progress", conclusion=None, run_attempt=1)
        self.assertEqual(len(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", listed)), 2, "this week's, under way")
        weekly.pop(0)
        self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", [{k: v for k, v in r.items() if k != "workflow_id"} for r in weekly]), [],
                         "runs that don't say which workflow they are of close nothing")
        GH.workflows = [*GH.workflows, {"id": 6, "name": "weekly"}]
        both = [run("success", f"2026-12-20T{n:02}:00:00Z", name="weekly") for n in (8, 9)]
        self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", both), [], "two green runs may be the other one's")
        self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", listed), [], "two of one name: nobody can say which")
        asked.clear()
        self.assertEqual(schedule.ci_passes(GH(), "acme", "app", "main", issue, "weekly", [dict(run("failure", "2026-12-21T09:00:00Z", name="weekly"), workflow_id=5)]), [])
        self.assertEqual(asked, [], "its newest result is a failure: nothing to read")

    def test_only_the_ci_doctors_close_this_way(self):
        self.assertEqual(doctorclose.CI_DOCTORS, ("ci-doctor", "ci-doctor-public"))


class OnTheForge(unittest.TestCase):
    """A repository that moved: its ticket is read there and closed there, through the broker."""

    class CI:
        name, id, visibility = "CI doctor", "ci-doctor", "any"
        allows_repo = staticmethod(lambda name: True)

    class Forge:
        """The lab forge, read and written through the by-home client. `moved`: a number from before the move, and its own now."""

        def __init__(self, issues=(), runs=(), text="name: tests  # the suite\n", other="name: other\n", moved=None, state="open"):
            self._other = other
            self._issues, self._runs, self._text, self._moved, self._state, self.did = list(issues), list(runs), text, moved or {}, state, []

        def repo(self, owner, repo):
            return {"name": repo, "full_name": f"{owner}/{repo}", "private": True, "archived": False, "default_branch": "main", "visibility": "private", "language": None}

        def issues(self, owner, repo, labels=None, state="open", since=None):
            return self._issues

        def branch_runs(self, owner, repo, branch):
            return self._runs

        def workflow_paths(self, owner, repo, ref):
            return [".forgejo/workflows/ci.yml", ".forgejo/workflows/other.yml"]

        def files_many(self, owner, repo, ref, paths):
            if isinstance(self._text, Exception):
                raise self._text
            return dict(zip(paths, (self._text, self._other)))

        def runs_list(self, owner, repo, *, workflow=None, branch=None):
            return [r for r in self._runs if r["name"] == workflow], True

        def issue(self, owner, repo, number):
            return {"number": self._moved.get(number, number), "state": self._state}

        def comment(self, owner, repo, number, body):
            self.did.append(("comment", repo, number))

        def close_issue(self, owner, repo, number, reason="completed"):
            self.did.append(("close", repo, number))

    def both(self, hub, forge):
        """The job's client, each repository's where it lives: it writes only when it was asked for to write."""
        def client(_gh, _cfg, _variable="", writes=False):
            return homes.ByHome(hub, forge, registry(brodec="forge", app="github"), "acme", write=forge if writes else None)
        return (mock.patch.object(schedule.homes, "by_pass", client), mock.patch.object(schedule, "GitHub", lambda *a, **k: hub),
                mock.patch.object(schedule.runtime, "github_from_env", lambda *_: hub), mock.patch.dict(os.environ, {"WRITE_TOKEN": "t", "TARGETS": "brodec,app"}))

    def run_ci(self, hub, forge):
        notes = []
        a, b, c, d = self.both(hub, forge)
        with a, b, c, d:
            closes = schedule.ci_doctor_closes(fx.cfg(), self.CI, notes)
            return closes, notes, schedule.close_ci_tickets(fx.cfg(), self.CI, {"closes": closes})

    def passes(self):
        return [{**run("success", f"2026-11-27T{hour}:00:00Z", name="ci.yml"), "path": ".forgejo/workflows/ci.yml"} for hour in ("10", "09")]

    def test_the_ci_doctors_ticket_closes_there_and_never_at_github(self):
        hub, forge = FakeGH(), self.Forge([ci_issue(100007, user="forge-engine@forge")], self.passes())
        closes, notes, lines = self.run_ci(hub, forge)
        self.assertEqual(([(c["repo"], c["number"]) for c in closes], notes), ([("brodec", 100007)], []), "the ticket names the workflow, the run its file")
        self.assertEqual(forge.did, [("comment", "brodec", 100007), ("close", "brodec", 100007)])
        self.assertEqual((hub.comments, hub.closed), ([], []))
        self.assertIn("closed acme/brodec#100007", lines[0])

    def test_a_persons_ticket_there_or_a_workflow_nobody_can_name_closes_nothing(self):
        self.assertEqual(self.run_ci(FakeGH(), self.Forge([ci_issue(100007, user="nick@forge")], self.passes()))[0], [])
        closes, notes, _ = self.run_ci(FakeGH(), self.Forge([ci_issue(100007, user="forge-engine@forge")], self.passes(), text=ForgeError(502, "x", "away")))
        self.assertEqual(closes, [])
        self.assertTrue(notes, "a file that can't be read is said")
        ticket, two = [ci_issue(100007, user="forge-engine@forge")], "name: tests\n"
        self.assertEqual(self.run_ci(FakeGH(), self.Forge(ticket, self.passes(), text=two, other=two))[:2], ([], []), "two of one name: nobody can say which")
        red = [{**run("failure", "2026-11-27T11:00:00Z", name="ci.yml"), "path": ".forgejo/workflows/ci.yml"}, *self.passes()]
        self.assertEqual(self.run_ci(FakeGH(), self.Forge(ticket, red))[0], [], "its newest run failed")

    def test_a_cleared_finding_closes_the_ticket_by_the_number_it_has_now(self):
        for state, did in (("open", [("comment", "brodec", 100003), ("close", "brodec", 100003)]), ("closed", [])):
            s2 = step(step(state_with_ticket(), [], NOW), [], NOW + timedelta(hours=1))
            plan = {"closes": [{**d, "repo": "brodec", "number": 554} for d in doctor.due_to_close(s2)]}
            hub, forge, notes = FakeGH(), self.Forge(moved={554: 100003}, state=state), []
            a, b, c, d = self.both(hub, forge)
            with a, b, c, d:
                schedule.close_doctor_tickets(fx.cfg(), Sched, plan, s2, notes)
            self.assertEqual((forge.did, notes, hub.comments, hub.closed), (did, [], [], []))

    def test_a_forge_that_refuses_leaves_the_ticket_for_the_next_run(self):
        s2 = step(step(state_with_ticket(), [], NOW), [], NOW + timedelta(hours=1))
        plan = {"closes": [{**d, "repo": "brodec", "number": 554} for d in doctor.due_to_close(s2)]}
        forge, notes = self.Forge(), []
        forge.comment = mock.Mock(side_effect=GitHubError(403, "POST", "x", "no"))
        a, b, c, d = self.both(FakeGH(), forge)
        with a, b, c, d:
            self.assertEqual(schedule.close_doctor_tickets(fx.cfg(), Sched, plan, s2, notes), [])
        self.assertIn("ci_gap:brodec", s2["clearing"])
        self.assertIn("403", notes[0])


class NoModel(unittest.TestCase):
    def test_the_digest_says_when_no_model_wrote(self):
        self.assertEqual(schedule.no_model_note({"ok": True}), [])
        self.assertEqual(schedule.no_model_note({"ok": False, "skipped": True}), [], "nothing changed: quiet, as before")
        self.assertIn("handed over nothing", schedule.no_model_note({"ok": False, "error": "the model's job handed over nothing"})[0])
        self.assertIn("no reason given", schedule.no_model_note({})[0])


if __name__ == "__main__":
    unittest.main()
