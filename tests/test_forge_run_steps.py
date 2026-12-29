"""Which of the engine's runs on the lab's forge wait for a runner (agentlib/forgeruns.py). The rows are Forgejo 15.0.13's own."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

from agentlib import forgeruns, forgestarts  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
import test_forge_starts as starts  # noqa: E402

NEVER = "1969-12-31T16:00:00-08:00"


def row(number: int, status: str, updated: str, **more) -> dict:
    return {"id": number, "workflow_id": "work-agent.yml", "index_in_repo": number, "ScheduleID": 0, "prettyref": "main", "is_ref_deleted": False, "is_fork_pull_request": False, "need_approval": False,
            "approved_by": 0, "event": "", "trigger_event": "workflow_dispatch", "status": status, "started": NEVER, "stopped": NEVER, "created": "2026-12-22T09:23:54-08:00", "updated": updated,
            "title": "x", "commit_sha": "a" * 40, "html_url": f"http://forge/acme/control/actions/runs/{number}", "trigger_user": {"login": "engine", "id": 1}, **more}


# half: its first job over, the next waits. mixed: at work. fork: waits for a person's yes. second: behind another in its group.
HALF, MIXED = row(2, "waiting", "2026-12-22T09:23:58-08:00", started="2026-12-22T09:23:55-08:00"), row(4, "running", "2026-12-22T09:23:57-08:00")
FORK = row(7, "waiting", "2026-12-22T09:24:23-08:00", is_fork_pull_request=True, need_approval=True, event="pull_request", trigger_event="pull_request", workflow_id="pull.yml")
SECOND = row(6, "waiting", "2026-12-22T09:23:59-08:00")


class Lists:
    """The forge's list of runs, by the state it is asked for."""

    def __init__(self, *rows, total=None):
        self.rows, self.total, self.asked = rows, total, []

    def __call__(self, path, params):
        self.asked.append(params["status"])
        found = [r for r in self.rows if r["status"] == params["status"]]
        page = found[params["limit"] * (params["page"] - 1):][:params["limit"]]
        return 200, {}, json.dumps({"workflow_runs": page, "total_count": self.total or len(found)}).encode()


class Unfinished(unittest.TestCase):
    def test_what_waits_since_when(self):
        ask = Lists(FORK, SECOND, HALF, MIXED, row(1, "success", "2026-12-22T09:24:00-08:00"))
        self.assertEqual([(r["id"], r["status"], r["updated_at"]) for r in forgeruns.unfinished(ask, "acme", "home")],
                         [(6, "queued", "2026-12-22T17:23:59Z"), (4, "in_progress", "2026-12-22T17:23:57Z"), (2, "queued", "2026-12-22T17:23:58Z")], "and none that waits for a person")
        self.assertEqual(ask.asked, ["waiting", "running", "blocked"])

    def test_one_that_moved_between_two_questions(self):
        self.assertEqual([r["status"] for r in forgeruns.unfinished(Lists(HALF, row(2, "running", "2026-12-22T09:30:00-08:00")), "acme", "home")], ["in_progress"])

    def test_a_list_that_is_not_whole_is_none(self):
        for ask in (Lists(HALF, total=9), Lists(*(row(n, "waiting", "2026-12-22T09:23:58-08:00") for n in range(1, forgeruns.MOST + 60))), Lists({**HALF, "updated": ""})):
            with self.assertRaises(ForgeError):
                forgeruns.unfinished(ask, "acme", "home")


class Settled(unittest.TestCase):
    def settled(self, numbers, steps, state="open"):
        run = forgestarts.as_run({**starts.chain("st-" + "1" * 32, "work app#7 new a2", state=state, at="2026-12-22T17:00:00Z"), "runs": numbers})
        (out,) = forgeruns.settle([run], steps)
        self.assertEqual({**out, "status": 0, "updated_at": 0}, {**run, "status": 0, "updated_at": 0}, "nothing else of it")
        return out["status"], out["updated_at"]

    def test_a_start_reads_as_the_step_it_is_in(self):
        now = forgeruns.unfinished(Lists(HALF, MIXED, SECOND), "acme", "home")
        self.assertEqual(self.settled([1, 2], now), ("queued", "2026-12-22T17:23:58Z"))
        self.assertEqual(self.settled([2, 4], now), ("in_progress", "2026-12-22T17:23:57Z"), "what is at work holds a machine")
        for numbers, steps in (([1, 2], None), ([1], now), ([], now)):
            self.assertEqual(self.settled(numbers, steps), ("in_progress", "2026-12-22T17:00:00Z"), "not said is never a wait")
        self.assertEqual(self.settled([2], now, "over")[0], "completed")

    def test_a_run_of_githubs_with_the_same_number_is_left_alone(self):
        run = {"id": 2, "status": "in_progress", "updated_at": "x"}
        self.assertEqual(forgeruns.settle([run], forgeruns.unfinished(Lists(HALF), "acme", "home")), [run])


class TheTick(unittest.TestCase):
    """From the fetch step to the planner's own list of runs."""

    setUp, post, fetch = (starts.TheLabSays.__dict__[name] for name in ("setUp", "post", "fetch"))

    def said(self, lists):
        going = {**starts.chain("st-" + "1" * 32, "work app#7 new a2"), "steps": [{"step": "prepare", "run": 1}, {"step": "agent", "run": 2}, {"step": "finish", "run": None}]}

        def read(body):
            if body["path"].endswith("/work.yml"):
                return 200, {"schema": 1, "status": 200, "total": "", "answer": {}}
            if lists is None:
                return 503, {}
            status, _headers, raw = lists(body["path"], body["params"])
            return 200, {"schema": 1, "status": status, "total": "", "answer": json.loads(raw)}
        self.answers = {"/v1/chain/show": (200, {"schema": 1, "chains": [going]}), "/v1/forge/read": read}
        return self.fetch({"app": ("work",)})[1]

    def test_the_wait_reaches_the_planner(self):
        for lists, status in ((Lists(HALF, MIXED), "queued"), (Lists(row(2, "running", "2026-12-22T09:30:00-08:00")), "in_progress"), (None, "in_progress")):
            place = self.said(lists)
            planner = starts.planner._Planner.__new__(starts.planner._Planner)
            planner.forge = place
            (run,) = planner.forge_runs()
            self.assertEqual(run["status"], status)
            self.assertEqual(place.held("work", "app"), "", "and it holds up no other start")

    def test_nothing_is_asked_while_no_start_is_open(self):
        lists = Lists(HALF)
        self.said(lists)
        self.answers["/v1/chain/show"] = (200, {"schema": 1, "chains": []})
        del lists.asked[:]
        self.assertIsNone(self.fetch({"app": ("work",)})[1].steps)
        self.assertEqual(lists.asked, [])


if __name__ == "__main__":
    unittest.main()
