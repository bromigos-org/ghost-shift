"""A commit's checks on the lab forge, for the job that waits for them before
the review (broker/forgetokens.py `checks`, POST /v1/forge/checks; control#2863).
The forge is a fake with Forgejo 15's answers, as a throwaway 15.0.13 gave
them on 2026-12-17.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgetokens  # noqa: E402
import test_forge_tokens  # noqa: E402
from test_broker import sign  # noqa: E402
from test_cache import cache_claims, work_claims  # noqa: E402

ONE, TWO, GONE = "a" * 40, "b" * 40, "c" * 40
NAME = "Unit tests (lab amd64)"


def setUpModule():
    test_forge_tokens.setUpModule()


class Forge:
    """The working copy: its commits, branches, the runs a push of a branch starts and their jobs, and statuses
    (which anybody's job could write, and which say nothing here)."""

    def __init__(self):
        self.commits, self.branches, self.statuses, self.calls, self.down = {ONE, TWO}, {"agent/issue-7": ONE}, {}, [], None
        self.runs, self.tasks = [], []

    def __call__(self, method, url, headers, body, timeout):
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path).split("/api/v1/repos/", 1)[1]
        self.calls.append((method, path, json.loads(body) if body else None))
        if self.down:
            return self.down, b"{}"
        rest = path.split("/", 2)[2]
        if method == "GET" and rest.startswith("branches/"):
            sha = self.branches.get(rest[len("branches/"):])
            return (200, json.dumps({"name": rest, "commit": {"id": sha}}).encode()) if sha else (404, b"{}")
        if method == "GET" and rest.startswith("git/commits/"):
            return (200, b"{}") if rest.rsplit("/", 1)[1] in self.commits else (404, b"{}")
        if method == "DELETE":
            return (204, b"") if self.branches.pop(rest[len("branches/"):], None) else (404, b"")
        if method == "POST" and rest == "branches":
            asked = json.loads(body)
            if asked["new_branch_name"] in self.branches:
                return 409, b"{}"
            self.branches[asked["new_branch_name"]] = asked["old_ref_name"]
            self.push(asked["old_ref_name"], f"refs/heads/{asked['new_branch_name']}")
            return 201, b"{}"
        if method == "GET" and rest.startswith("commits/"):
            return 200, json.dumps({"state": "pending", "statuses": self.statuses.get(rest.split("/")[1]) or None}).encode()
        if method == "GET" and rest.startswith("actions/"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if rest == "actions/runs":
                listed = [r for r in self.runs if r["commit_sha"] == query["head_sha"][0]]
            else:
                listed = list(self.tasks)
            listed = sorted(listed, key=lambda x: -x["id"])
            total = len(listed)
            page, limit = int(query.get("page", ["1"])[0]), int(query.get("limit", ["50"])[0])
            listed = listed[(page - 1) * limit:page * limit]
            if rest == "actions/runs" and getattr(self, "short_runs", False):
                total = total + 5
            if rest == "actions/tasks" and getattr(self, "short_tasks", False):
                total, listed = total + 5, (listed if page == 1 else [])
            return 200, json.dumps({"workflow_runs": listed, "total_count": total}).encode()
        raise AssertionError((method, path))

    def push(self, sha, ref, file="lab-checks.yml", event="push"):
        """A push that starts the lab checks' workflow: one run, one job of NAME, waiting."""
        number = len(self.runs) + 1
        self.runs.append({"id": number, "index_in_repo": number, "commit_sha": sha, "event": event, "workflow_id": file, "status": "waiting",
                          "event_payload": json.dumps({"ref": ref}), "created": f"2026-12-22T10:00:{number:02d}Z"})
        self.tasks.append({"id": len(self.tasks) + 1, "name": NAME, "head_sha": sha, "event": event, "run_number": number, "workflow_id": file,
                           "status": "waiting", "created_at": f"2026-12-22T10:00:{number:02d}Z"})

    def say(self, sha, name, state, said="", event="push", workflow="Lab checks"):
        """A job of the newest run of `sha` ends in `state` (Forgejo's task words: success, failure, cancelled, ...)."""
        for task in sorted(self.tasks, key=lambda t: -t["id"]):
            if task["head_sha"] == sha and task["name"] == name:
                task["status"] = state
                return

    def write_status(self, sha, name, state, said):
        """What any job's own token can do: a status of any name on any commit."""
        self.statuses.setdefault(sha, []).insert(0, {"context": f"Lab checks / {name} (push)", "status": state, "description": said})


class Checks(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.forge = Forge()
        self.tokens.http = self.forge

    def ask(self, sha=ONE, issue=7, repo="agents", again=False, claims=None, **extra):
        headers = {"authorization": f"Bearer {sign(claims or work_claims())}"}
        return self.broker.handle("POST", "/v1/forge/checks", headers, "192.0.2.61",
                                  json.dumps({"repo": repo, "issue": issue, "sha": sha, "again": again, **extra}).encode())

    def test_the_first_ask_starts_them_and_the_next_only_reads(self):
        status, answer = self.ask()
        self.assertEqual((status, answer), (200, {"candidate": "started", "checks": []}), "just pushed: nothing told yet")
        self.assertEqual(self.forge.branches["candidate/issue-7"], ONE)
        self.assertTrue(all(path.split("/")[0].endswith("-work") and path.split("/")[1] == "agents" for _m, path, _b in self.forge.calls), "the working copy, never the mirror")
        self.forge.say(ONE, NAME, "success")
        self.forge.calls.clear()
        self.assertEqual(self.ask()[1], {"candidate": "there", "checks": [{"name": NAME, "state": "success", "said": "Successful in the lab"}]}, "the latest word of each")
        self.assertEqual({m for m, _p, _b in self.forge.calls}, {"GET"})

    def test_a_later_rounds_commit_moves_the_branch(self):
        self.ask()
        self.assertEqual(self.ask(sha=TWO)[1]["candidate"], "started")
        self.assertEqual(self.forge.branches, {"agent/issue-7": ONE, "candidate/issue-7": TWO})

    def test_the_same_commit_is_started_again_only_when_asked(self):
        self.ask()
        self.forge.say(ONE, NAME, "cancelled")
        self.assertEqual(self.ask()[1]["candidate"], "there")
        self.assertEqual(self.ask(again=True)[1], {"candidate": "started", "checks": []}, "never the cancelled push's word")
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "pending", "said": "Waiting to run"}], "then the new push's run")

    def test_a_commit_the_forge_does_not_hold_is_absent_and_moves_nothing(self):
        self.ask()
        self.assertEqual(self.ask(sha=GONE), (200, {"candidate": "absent", "checks": []}))
        self.assertEqual(self.forge.branches["candidate/issue-7"], ONE)

    def test_a_status_anybodys_job_wrote_is_no_result(self):
        self.ask()
        self.forge.write_status(ONE, NAME, "success", "Successful in 1s")
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "pending", "said": "Waiting to run"}])

    def test_a_job_of_another_commit_event_run_branch_or_workflow_is_no_result(self):
        self.ask()
        for other in ({"ref": "refs/heads/candidate/issue-8"}, {"ref": "refs/tags/candidate/issue-7"}, {"file": "mine.yml"}, {"event": "pull_request"}):
            self.forge.push(ONE, other.get("ref", "refs/heads/candidate/issue-7"), file=other.get("file", "lab-checks.yml"), event=other.get("event", "push"))
            self.forge.tasks[-1]["status"] = "success"
        self.forge.push(TWO, "refs/heads/candidate/issue-7")
        self.forge.tasks[-1]["status"] = "success"
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "pending", "said": "Waiting to run"}], "only ONE's own run, still waiting")

    def test_one_failed_job_of_a_name_makes_the_name_red(self):
        self.ask()
        self.forge.say(ONE, NAME, "success")
        twin = dict(self.forge.tasks[-1], id=99, status="failure")
        self.forge.tasks.append(twin)
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "failure", "said": "Failing after a run in the lab"}])

    def test_both_lab_checks_workflows_of_a_candidate_count(self):
        self.ask()
        self.forge.say(ONE, NAME, "success")
        self.forge.push(ONE, "refs/heads/candidate/issue-7", file="lab-candidate.yml")
        self.forge.tasks[-1].update(name="Broker tests (lab)", status="failure")
        checks = self.ask()[1]["checks"]
        self.assertEqual([(c["name"], c["state"]) for c in checks], [("Broker tests (lab)", "failure"), (NAME, "success")])

    def test_a_failure_wins_over_a_cancelled_twin_and_a_long_name_is_no_check(self):
        self.ask()
        self.forge.say(ONE, NAME, "failure")
        self.forge.tasks.append(dict(self.forge.tasks[-1], id=98, status="cancelled"))
        self.forge.tasks.append(dict(self.forge.tasks[-1], id=97, status="success", name=NAME + " " + "x" * 80))
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "failure", "said": "Failing after a run in the lab"}])

    def test_a_list_cut_short_by_the_forge_leaves_greens_waiting(self):
        self.ask()
        self.forge.say(ONE, NAME, "success")
        self.forge.short_tasks = True                                # says there are more, gives no more
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "pending", "said": "Waiting to run"}])

    def test_a_failed_twin_on_a_later_page_and_past_the_cap_still_counts(self):
        self.ask()
        self.forge.say(ONE, NAME, "success")
        run = self.forge.tasks[-1]["run_number"]
        for n in range(forgetokens.MAX_LISTED + 10):                 # more names than are kept, and a second page
            self.forge.tasks.append({"id": 1000 + n, "name": f"other {n}", "head_sha": ONE, "event": "push", "run_number": run,
                                     "workflow_id": "lab-checks.yml", "status": "success", "created_at": "2026-12-22T10:00:01Z"})
        self.forge.tasks.append(dict(self.forge.tasks[0], id=1, status="failure"))   # the oldest entry: the last page
        found = {c["name"]: c["state"] for c in self.ask()[1]["checks"]}
        # Past the cap a name is not told at all (labchecks.judge then waits for it); a failed twin is never hidden as green.
        self.assertNotEqual(found.get(NAME), "success")
        self.assertLessEqual(len(found), forgetokens.MAX_CHECKS)
        for task in self.forge.tasks[1:forgetokens.MAX_LISTED + 11]:   # within the cap, the failure on the last page still wins
            task["name"] = NAME if task["id"] % 2 else "other"
        self.assertEqual({c["name"]: c["state"] for c in self.ask()[1]["checks"]}[NAME], "failure")

    def test_a_runs_list_cut_short_leaves_greens_waiting(self):
        self.ask()
        self.forge.say(ONE, NAME, "success")
        self.forge.short_runs = True
        self.assertEqual(self.ask()[1]["checks"], [{"name": NAME, "state": "pending", "said": "Waiting to run"}])

    def test_times_in_two_zones_are_compared_as_times(self):
        self.ask()
        self.forge.say(ONE, NAME, "success")
        run = self.forge.runs[-1]
        run["created"] = "2026-12-22T10:00:01Z"                      # the run in UTC
        for task in self.forge.tasks:
            task["created_at"] = "2026-12-22T02:00:03-08:00"         # its jobs in Pacific time: 10:00:03Z, after the run
        for n in range(forgetokens.MAX_LISTED + 5):                  # more of them, filling the first page
            self.forge.tasks.append({"id": 500 + n, "name": "other", "head_sha": ONE, "event": "push", "run_number": run["index_in_repo"],
                                     "workflow_id": "lab-checks.yml", "status": "success", "created_at": "2026-12-22T02:00:05-08:00"})
        self.forge.tasks.append(dict(self.forge.tasks[0], id=0, status="failure", created_at="2026-12-22T02:00:02-08:00"))  # on the last page
        found = {c["name"]: c["state"] for c in self.ask()[1]["checks"]}
        # As text "2026-12-22T02:00:05-08:00" < "2026-12-22T10:00:01Z": the list would have ended on the first page, as whole.
        self.assertEqual(found[NAME], "failure")

    def test_a_time_that_cannot_be_read_never_ends_the_list(self):
        self.assertIsNone(forgetokens._moment("yesterday"))
        self.assertIsNone(forgetokens._moment("2026-12-22T10:00:00"))   # no zone: not a time to compare

    def test_no_run_yet_is_nothing_never_green(self):
        self.forge.branches["candidate/issue-7"] = ONE           # made, and no run of it has come yet
        self.assertEqual(self.ask()[1], {"candidate": "there", "checks": []})

    def test_a_forge_that_is_away_is_unavailable_never_an_empty_answer(self):
        for code in (500, 401, 403):
            self.forge.down = code
            self.assertEqual(self.ask()[0], 503, code)

    def test_work_yml_in_agents_alone_once_per_token_and_held_to_its_shape(self):
        self.assertEqual(self.ask(claims=cache_claims())[0], 403, "cache.yml has nothing to ask here")
        for changes in ({"environment": "agent-account-1"}, {"event_name": "pull_request"}, {"runner_environment": "github-hosted"}):
            self.assertEqual(self.ask(claims=work_claims(**changes))[0], 403, changes)
        token = sign(work_claims())
        body = json.dumps({"repo": "agents", "issue": 7, "sha": ONE, "again": False}).encode()
        sent = [self.broker.handle("POST", "/v1/forge/checks", {"authorization": f"Bearer {token}"}, "192.0.2.61", body)[0] for _ in range(2)]
        self.assertEqual(sent, [200, 403], "a token is used once")
        for bad in ({"sha": "main"}, {"sha": ONE[:12]}, {"issue": 0}, {"issue": True}, {"repo": "../x"}, {"repo": "other/agents"}, {"again": 1}, {"branch": "main"}):
            self.assertEqual(self.ask(**bad)[0], 400, bad)
        self.assertEqual(self.broker.handle("GET", "/v1/forge/checks", {}, "192.0.2.61", b"")[0], 405)

    def test_off_without_the_forge_or_for_a_repository_it_leaves_out(self):
        self.tokens.repos = {"example": frozenset({"example/other"})}
        self.assertEqual(self.ask()[0], 403)
        self.broker.egress.forge = None
        self.assertEqual(self.ask()[0], 404)
        self.assertEqual(self.forge.calls, [])


if __name__ == "__main__":
    unittest.main()
