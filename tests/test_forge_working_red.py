"""The engine's own change on the lab forge is tested in the working copy (`<org>-work/<name>`): a FAILED,
finished run of its head's push there is one of its failed checks (forgechecks.py `working_red`, planner
`commit_state(work=...)`), with its failed jobs' tasks for the log. A run that is missing, waiting, running or
cancelled holds nothing, and a green one is no pass either. One that can't be read is not known yet: never green."""

import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import planner  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from fake_github import SHA  # noqa: E402
from test_forge_checks import AT, FOLDER, RUNS, STATUSES, UNREAD, client, run, status  # noqa: E402
from test_forge_read import Asked  # noqa: E402

THERE, THERE_TASKS = RUNS.replace("acme/", "acme-work/"), "repos/acme-work/app/actions/tasks"
BRANCH = "agent/issue-9"


def pushed(number, **more):
    return run(number, **{"prettyref": BRANCH, **more})


def tasks(*rows):
    """(id, job, state, run number) of the working copy's tasks, oldest first."""
    made = [{"id": n, "name": name, "run_number": number, "status": state, "created_at": AT, "updated_at": AT, "run_started_at": AT} for n, name, state, number in rows]
    return {THERE_TASKS: (200, {"workflow_runs": made[::-1], "total_count": len(made)})}


def asked(there, there_tasks=None, home_runs=(), said=(), total=None):
    return Asked({**FOLDER, STATUSES: (200, list(said), len(said)), RUNS: (200, {"workflow_runs": list(home_runs), "total_count": len(home_runs)}),
                  THERE: (200, {"workflow_runs": list(there), "total_count": len(there) if total is None else total}), **(there_tasks or tasks())})


class WorkingRed(unittest.TestCase):
    def red(self, there, there_tasks=None, **more):
        return client(asked(there, there_tasks, **more)).working_red("acme", "app", SHA, BRANCH)

    def test_a_failed_run_gives_its_failed_jobs_as_failed_checks_by_their_tasks(self):
        found = self.red([pushed(7, status="failure")], tasks((40, "unit", "failure", 7), (41, "lint", "success", 7), (42, "other", "failure", 6)))
        self.assertEqual([(c["id"], c["name"], c["status"], c["conclusion"], c["app"]["slug"]) for c in found],
                         [(40, "ci.yml / unit (push)", "completed", "failure", "github-actions")])

    def test_a_job_whose_newest_try_passed_is_no_failure(self):
        self.assertEqual([c["id"] for c in self.red([pushed(7, status="failure")], tasks((40, "unit", "failure", 7), (43, "unit", "success", 7), (44, "lint", "failure", 7)))], [44])
        self.assertEqual([c["id"] for c in self.red([pushed(7, status="failure")], tasks((40, "unit", "success", 7), (43, "unit", "failure", 7)))], [43])

    def test_nothing_but_a_finished_failure_counts(self):
        for state in ("success", "running", "waiting", "blocked", "cancelled", "skipped"):
            self.assertEqual(self.red([pushed(7, status=state)], tasks((40, "unit", "failure", 7))), [], state)
        self.assertEqual(self.red([]), [], "no run at all")

    def test_only_the_newest_run_of_a_workflow_on_its_head_and_branch(self):
        self.assertEqual(self.red([pushed(8), pushed(7, status="failure")], tasks((40, "unit", "failure", 7))), [], "run again and green")
        self.assertEqual(self.red([pushed(8, status="running"), pushed(7, status="failure")], tasks((40, "unit", "failure", 7))), [], "run again and going")
        for other in (pushed(7, status="failure", commit_sha="b" * 40), pushed(7, status="failure", prettyref="agent/issue-8"),
                      pushed(7, status="failure", event="pull_request", trigger_event="pull_request")):
            self.assertEqual(self.red([other], tasks((40, "unit", "failure", 7))), [], other)

    def unknown(self, found, why=""):
        self.assertEqual([(c["status"], c["conclusion"]) for c in found], [("queued", None)], why)

    def test_what_is_not_read_whole_is_not_known_yet(self):
        self.unknown(self.red([pushed(7, status="failure")], tasks((40, "unit", "failure", 7)), total=300), "a list cut short")
        self.unknown(self.red([pushed(7, status="failure")], tasks((40, "unit", "failure", 7), (43, "unit", "success", 7))), "a failed run whose jobs all passed")
        self.assertEqual(client(asked([pushed(7, status="failure")])).working_red("acme", "app", SHA, ""), [], "no branch")
        for error in (ForgeError(500, "runs", "x"), ForgeError(403, "runs", "x"), ForgeError(0, "runs", "x")):
            forge = client(asked([pushed(7, status="failure")]))
            with mock.patch.object(type(forge), "_runs", side_effect=error):
                self.unknown(forge.working_red("acme", "app", SHA, BRANCH), error)
        self.unknown(self.red([pushed(7, status="failure")], {THERE_TASKS: (500, {})}), "its tasks not read")
        forge = client(asked([]))
        with mock.patch.object(type(forge), "_runs", side_effect=ForgeError(404, "runs", "x")):
            self.assertEqual(forge.working_red("acme", "app", SHA, BRANCH), [], "Actions is off there: nothing will come")

    def test_a_workflow_file_the_forge_cannot_read_is_a_failed_check(self):
        forge = client(asked([pushed(7, status="failure")]))
        (check,) = forge.working_red("acme", "app", SHA, BRANCH)
        self.assertEqual((check["name"], check["status"], check["conclusion"]), ("ci.yml (push)", "completed", "failure"))
        self.assertEqual(forge.job_log_tail("acme", "app", check["id"], 100), UNREAD)

    def test_its_log_is_asked_by_the_task(self):
        forge = client(asked([pushed(7, status="failure")], tasks((40, "unit", "failure", 7))))
        (check,) = forge.working_red("acme", "app", SHA, BRANCH)
        self.assertEqual(forge.job_log_tail("acme", "app", check["id"], 100), "app 40 100", "the broker finds the task in the working copy (broker/forgelogs.py)")


class TheHeadsState(unittest.TestCase):
    def state(self, there, there_tasks=None, work=BRANCH, **more):
        return planner.commit_state(client(asked(there, there_tasks, **more)), "acme", "app", SHA, "", work=work)

    def test_a_red_run_there_makes_the_head_red(self):
        self.assertEqual(self.state([pushed(7, status="failure")], tasks((40, "unit", "failure", 7))), ("failure", ["ci.yml / unit (push)"], []))

    def test_a_green_or_unfinished_one_changes_nothing(self):
        good = status(5, creator={"login": "nick", "id": 1}, context="lab / fine", target_url="")
        for state in ("success", "running", "cancelled"):
            self.assertEqual(self.state([pushed(7, status=state)], tasks((40, "unit", "failure", 7))), ("none", [], []), state)
            self.assertEqual(self.state([pushed(7, status=state)], said=[good]), ("success", [], []), state)
        self.assertEqual(self.state([pushed(7, status="failure")], tasks((40, "unit", "failure", 7)), work=None), ("none", [], []), "not asked")

    def test_what_could_not_be_read_there_is_never_green(self):
        good = status(5, creator={"login": "nick", "id": 1}, context="lab / fine", target_url="")
        for there_tasks in ({THERE_TASKS: (500, {})}, tasks((40, "unit", "success", 7))):
            self.assertEqual(self.state([pushed(7, status="failure")], there_tasks, said=[good])[0], "pending")

    def test_the_fix_choices_failure_text_has_the_jobs_lines(self):
        """planner `failure_text`, which picks the tests a fix must make pass, reads the failed job's log by its task."""
        forge, ci = client(asked([pushed(7, status="failure")], tasks((40, "unit", "failure", 7)))), {}
        _state, failed, _pending = planner.commit_state(forge, "acme", "app", SHA, "", seen=ci, work=BRANCH)
        planning = types.SimpleNamespace(gh=forge, org="acme", _failure_texts={})
        text = planner._Planner.failure_text(planning, "app", SHA, {**ci, "failed": failed})
        self.assertIn("ci.yml / unit (push): conclusion: failure", text)
        self.assertIn("app 40 8192", text, "the log the broker gives for task 40")

    def test_the_pull_request_names_its_working_copy(self):
        """In the shape the forge's client gives: until 2026-12-27 this asked for a name the client had already written over
        (forgeread.py `_side`), so no tick ever looked at the working copy's checks."""
        def pull(full, ref=BRANCH):
            side = {"ref": ref, "label": ref, "sha": SHA, "repo": {"full_name": full}}
            return {"head": client(asked([]))._side(side, "app", "pulls/1")}
        self.assertEqual(planner.work_branch("acme", "app", pull("acme-work/app")), BRANCH)
        self.assertEqual(planner.work_branch("acme", "app", pull("Acme-Work/App")), BRANCH)
        for other in (pull("acme/app"), pull("someone/app"), pull("acme-work/site"), pull("acme-work/app", ref=""), {}, {"head": None}):
            self.assertIsNone(planner.work_branch("acme", "app", other), other)


if __name__ == "__main__":
    unittest.main()
