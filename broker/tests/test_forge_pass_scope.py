"""A pass's scope on the forge routes (aaf43e20's pass kinds; broker/forgewrites.py and
broker/forgelogs.py): a work or review run writes and reads only on its own ticket and pull
request, a schedule's only in its repositories and only on tickets the engine wrote by our
store's record; every refusal is counted where the shift doctor reads it. The forge, the
store and the pass are fakes.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgelogs  # noqa: E402
import forgewrites  # noqa: E402
import test_forge_issue  # noqa: E402
import test_forge_log  # noqa: E402
import test_forge_tokens  # noqa: E402

KEY = "a" * 64


def setUpModule():
    test_forge_tokens.setUpModule()


class Scope:
    def __init__(self, repos, issue=None, pull=None, subject=None):
        self.repos, self.issue, self.pull, self.subject = list(repos), issue, pull, subject

    def has(self, repo):
        return repo.lower() in {r.lower() for r in self.repos}


class Writes(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.fake = test_forge_issue.Forge()
        self.fake.now = lambda: self.now
        self.fake.issues[100002] = {"id": 2, "number": 100002, "title": "Other", "body": "x", "state": "open", "labels": [], "assignees": [],
                                    "user": {"login": "owner-person"}, "html_url": "f/100002"}
        work = {"full_name": "example-org-work/app"}
        self.fake.pulls = {100003: {"number": 100003, "head": {"ref": "agent/issue-100001", "sha": "c" * 40, "repo": work}},
                           100004: {"number": 100004, "head": {"ref": "agent/issue-9", "sha": "d" * 40, "repo": work}},
                           100005: {"number": 100005, "head": {"ref": "agent/issue-100001", "sha": "e" * 40, "repo": {"full_name": "somebody/app"}}}}
        original = self.fake._route

        def route(method, rest, query, data, speaker):
            parts = rest.split("/")
            if parts[0] == "pulls" and len(parts) == 2:
                found = self.fake.pulls.get(int(parts[1]))
                return (200, json.dumps(found).encode()) if found else (404, b"{}")
            if parts[0] == "issues" and len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) in self.fake.pulls and int(parts[1]) not in self.fake.issues:
                self.fake.issues[int(parts[1])] = {"id": 3, "number": int(parts[1]), "title": "PR", "body": "", "state": "open", "labels": [],
                                                   "assignees": [], "user": {"login": "ghost-builder"}, "html_url": "p", "pull_request": {"merged": False}}
            return original(method, rest, query, data, speaker)
        self.fake._route = route
        self.tokens.http = self.fake
        self.writer = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)
        self.origins = {}
        self.writer.who = lambda method, path, business, body: (200, self.origins.get(body["number"], {"schema": 1, "whole": False, "origin": None}))

    def write(self, scope, action="comment", key=KEY, **fields):
        fields = fields or {"issue": 100001, "text": "x"}
        return self.writer.write("example", "example-org/app", {"repo": "app", "action": action, "key": key, "as": "engine", **fields},
                                 "work.yml#1", scope=scope)

    def test_a_work_run_writes_on_its_own_ticket_and_its_own_pull_request_alone(self):
        own = Scope(["app"], issue=100001)
        self.assertEqual(self.write(own)[1], "written")
        self.assertEqual(self.write(own, key="b" * 64, issue=100002, text="x"), (None, "out_of_scope"))
        self.assertEqual(self.write(own, key="c" * 64, issue=100003, text="x")[1], "written", "its pull request, by its branch")
        self.assertEqual(self.write(own, key="d" * 64, issue=100004, text="x"), (None, "out_of_scope"), "another run's pull request")
        self.assertEqual(self.write(own, key="9" * 64, issue=100005, text="x"), (None, "out_of_scope"), "the run's branch name, from another fork")
        self.assertEqual(self.write(own, "add_labels", key="8" * 64, issue=100003, labels=["agent-working"])[1], "written", "a label on its pull request")
        self.assertEqual(self.write(Scope(["web"], issue=100001), key="e" * 64), (None, "out_of_scope"), "another repository")
        self.assertEqual(self.writer.refused, {"out_of_scope": 4})

    def test_a_fix_run_writes_on_its_ticket_and_the_pull_request_it_fixes(self):
        fix = Scope(["app"], issue=100001, pull=100004)
        self.assertEqual(self.write(fix)[1], "written")
        self.assertEqual(self.write(fix, key="b" * 64, issue=100004, text="x"), (None, "out_of_scope"),
                         "a pull request named as the one to fix, on another run's branch: its number alone proves nothing")
        self.assertEqual(self.write(Scope(["app"], issue=100001, pull=100003), key="d" * 64, issue=100003, text="x")[1], "written",
                         "the one it was sent to fix, on its own branch")
        self.assertEqual(self.write(fix, key="c" * 64, issue=100002, text="x"), (None, "out_of_scope"))

    def test_a_review_run_writes_on_its_pull_request_alone(self):
        review = Scope(["app"], pull=100003)
        self.assertEqual(self.write(review, issue=100003, text="x")[1], "written")
        self.assertEqual(self.write(review, key="b" * 64), (None, "out_of_scope"))
        self.assertEqual(self.write(Scope(["app"], pull=100001), key="c" * 64), (None, "out_of_scope"), "a ticket's number named as its pull request")

    def test_a_second_review_edits_the_first_one_s_comment_and_no_other(self):
        """The forge says a pull request's comment in `pull_request_url` and leaves `issue_url` empty."""
        review = Scope(["app"], pull=100003)
        said = self.write(review, issue=100003, text="Approved.")[0]
        self.assertEqual((self.fake.comments[-1]["issue_url"], self.fake.comments[-1]["pull_request_url"][-13:]), ("", "/pulls/100003"))
        edited, how = self.write(review, "edit_comment", key="b" * 64, comment=said["id"], text="Changes, please.")
        self.assertEqual((edited["body"], how), ("Changes, please.", "written"))
        self.assertEqual(len(self.fake.comments), 1)
        ticket = self.write(Scope(["app"], issue=100001), key="c" * 64, issue=100001, text="x")[0]
        other = self.write(Scope(["app"], issue=100001), key="d" * 64, issue=100003, text="x")[0]
        for scope, comment in ((review, ticket), (Scope(["app"], pull=100004), other), (Scope(["app"], issue=9), ticket)):
            self.assertEqual(self.write(scope, "edit_comment", key="e" * 64, comment=comment["id"], text="v2"), (None, "out_of_scope"))
        # Where it is must be said once: neither, or two different places, is no comment of ours.
        for said_at in ({"issue_url": "", "pull_request_url": ""}, {"issue_url": "https://forge/example-org/app/issues/100001"}):
            self.fake.comments[0].update(said_at)
            self.assertEqual(self.write(review, "edit_comment", key="f" * 64, comment=said["id"], text="v3"), (None, "no_comment"), said_at)
            self.fake.comments[0]["pull_request_url"] = "https://forge/example-org/app/pulls/100003"

    def test_a_ticket_that_is_one_per_key_is_not_a_work_or_review_runs_to_ask(self):
        # It may be there already, and is then brought up to date: another ticket's text.
        fields = {"title": "T", "text": "x", "labels": [], "assignees": [], "milestone": ""}
        for scope in (Scope(["app"], issue=100001), Scope(["app"], pull=100003), Scope(["app"], subject="plane:ticket 7")):
            self.assertEqual(self.write(scope, "create", key="b" * 64, one=True, **fields), (None, "out_of_scope"))
            self.assertEqual(self.write(scope, "create", key="c" * 64, **fields)[1] in ("written", "there"), True, "a new ticket stays its to file")
        self.assertEqual(self.write(Scope(["app"]), "create", key="d" * 64, one=True, **fields)[1], "written", "a scheduled run's")

    def test_a_pull_request_named_as_the_runs_ticket_proves_nothing(self):
        # Issue and pull numbers share one sequence: another fork's pull request named as the run's ticket.
        stolen = Scope(["app"], issue=100005)
        self.assertEqual(self.write(stolen, issue=100005, text="x"), (None, "out_of_scope"))
        self.assertEqual(self.write(stolen, "add_labels", key="b" * 64, issue=100005, labels=["agent-working"]), (None, "out_of_scope"))

    def test_a_close_retried_on_a_pull_request_takes_no_label_off(self):
        # A close is a ticket's change: refused on a pull request, and its retry's cleanup never reaches one.
        own = Scope(["app"], issue=100001)
        self.write(own, "add_labels", key="b" * 64, issue=100003, labels=["not planned"])
        ask = {"issue": 100003, "reason": "not_planned"}
        self.assertEqual(self.write(own, "close", key="c" * 64, **ask), (None, "no_issue"))
        done_key = forgewrites.hashlib.sha256(f"example\nexample-org/app\n{forgewrites.bound_key({'repo': 'app', 'action': 'close', 'key': 'c' * 64, 'as': 'engine', **ask}, 'work.yml')}".encode()).hexdigest()
        self.writer.done.put(done_key, "pending")
        self.assertEqual(self.write(own, "close", key="c" * 64, **ask), (None, "uncertain"))
        self.assertIn("not planned", [label["name"] for label in self.fake.issues[100003]["labels"]])

    def test_a_schedule_writes_only_on_tickets_the_engine_wrote_by_our_record(self):
        schedule = Scope(["app"])
        engine = {"schema": 1, "whole": True, "origin": {"kind": "issue", "old": 4321, "author": {"id": 1, "login": "bromigos-agent[bot]"}}}
        self.origins[100001] = engine
        found = self.writer.write("bromigos" if False else "example", "example-org/app",
                                  {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 100001, "text": "x"}, "schedule.yml#1", scope=schedule)
        self.assertEqual(found, (None, "not_engines"), "the example business lists no engine logins: a person's")
        self.writer.engine_logins = {"example": frozenset({"github-actions[bot]", "bromigos-agent[bot]"})}
        self.assertEqual(self.write(schedule)[1], "written")
        # VECTOR's or the builders' account, and the owner's: a person's.
        for login in ("bromigodev", "a-person"):
            self.origins[100002] = {"schema": 1, "whole": True, "origin": {"kind": "issue", "old": 5, "author": {"id": 2, "login": login}}}
            self.assertEqual(self.write(schedule, key=("b" * 63) + login[0], issue=100002, text="x"), (None, "not_engines"), login)
        # Born on the forge, the record whole: the forge's author says.
        self.origins[100002] = {"schema": 1, "whole": True, "origin": None}
        self.assertEqual(self.write(schedule, key="c" * 64, issue=100002, text="x"), (None, "not_engines"), "a person wrote it on the forge")
        # Unknown, an old store, no answer: a person's.
        self.writer.who = lambda *a: (404, None)
        self.assertEqual(self.write(schedule, key="d" * 64), (None, "not_engines"))
        self.writer.who = None
        self.assertEqual(self.write(schedule, key="e" * 64), (None, "not_engines"))
        self.assertEqual(self.write(schedule, "create", key="f" * 64, title="t", text="", labels=[], assignees=[], milestone="")[1], "written",
                         "a new ticket in its repository")
        self.assertGreaterEqual(self.writer.refused["not_engines"], 5)

    def test_the_named_engine_logins_and_no_one_else(self):
        self.assertEqual(forgewrites.ENGINE_GITHUB_LOGINS["bromigos"], frozenset({"github-actions[bot]", "bromigos-agent[bot]"}))
        for login in ("bromigodev", "a-person", "bromigos-lab-events[bot]", "bromigos-merge-queue[bot]"):
            self.assertNotIn(login, forgewrites.ENGINE_GITHUB_LOGINS["bromigos"], login)

    def test_a_split_work_runs_finish_writes_as_work_yml_and_only_with_its_pass(self):
        own = Scope(["app"], issue=100001)
        ask = {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 100001, "text": "x"}
        self.assertEqual(self.writer.write("example", "example-org/app", ask, "work-finish.yml#7", scope=own)[1], "written")
        self.assertEqual(self.writer.write("example", "example-org/app", {**ask, "key": "b" * 64, "issue": 100002}, "work-finish.yml#7", scope=own),
                         (None, "out_of_scope"))
        self.assertFalse(forgewrites.allowed("work-finish.yml", "create", "engine"))
        import broker as broker_mod
        self.assertTrue(broker_mod._scope_fits("work-finish.yml", own))
        self.assertFalse(broker_mod._scope_fits("work-finish.yml", Scope(["app"])), "a bare repository list is no finish's scope")

    def test_the_forges_schedule_file_writes_as_schedule_yml_and_edits_nothing(self):
        import broker as broker_mod
        ask = {"repo": "app", "action": "create", "key": KEY, "as": "engine", "title": "t", "text": "x", "labels": [], "assignees": [], "milestone": ""}
        self.assertEqual(self.writer.write("example", "example-org/app", ask, "schedule-file.yml#7", scope=Scope(["app"]))[1], "written")
        self.assertEqual(self.writer.write("example", "example-org/app", {**ask, "key": "b" * 64}, "schedule-file.yml#7", scope=Scope(["other"])), (None, "out_of_scope"))
        self.assertEqual(self.writer.write("example", "example-org/app", {"repo": "app", "action": "comment", "key": "c" * 64, "as": "engine", "issue": 100002, "text": "x"},
                                           "schedule-file.yml#7", scope=Scope(["app"])), (None, "not_engines"), "a person's ticket")
        self.assertEqual(forgewrites.ISSUE_WRITERS["schedule-file.yml"][0] - {"edit"}, forgewrites.ISSUE_WRITERS["schedule.yml"][0], "edit: test_forge_state_edit.py")
        self.assertEqual(forgewrites.ISSUE_WRITERS["review-report.yml"], forgewrites.ISSUE_WRITERS["review.yml"])
        self.assertTrue(broker_mod._scope_fits("review-report.yml", Scope(["app"], pull=9)))
        self.assertFalse(broker_mod._scope_fits("review-report.yml", Scope(["app"], issue=7, pull=9)), "its ticket is not a review's to write on")
        self.assertFalse(broker_mod._scope_fits("review-report.yml", Scope(["app"])))
        for action in ("assign", "add_labels", "remove_label", "reopen"):
            self.assertFalse(forgewrites.allowed("schedule-file.yml", action, "engine"), action)
        self.assertTrue(broker_mod._scope_fits("schedule-file.yml", Scope(["app"])))
        self.assertFalse(broker_mod._scope_fits("schedule-file.yml", Scope(["app"], issue=7)))
        self.assertTrue(broker_mod._scope_fits("schedule-report.yml", Scope(["app"])))
        for file in ("schedule-file.yml", "schedule-report.yml"):
            self.assertEqual([kind for kind, files in broker_mod.PASS_ASKERS.items() if file in files], ["ledger", "forge_tickets", "forge_issue"])

    def test_an_identity_token_is_as_before(self):
        self.assertEqual(self.write(None, issue=100002, text="x")[1], "written")


class RealPass(test_forge_tokens.ForgeCase):
    """A real run's pass (43 characters) through the route, by Broker.prove_writer, with the ProvenRun the
    pass door gives (a Business object, no spend, its scope)."""

    def setUp(self):
        super().setUp()
        import broker as broker_mod
        self.fake = test_forge_issue.Forge()
        self.fake.now = lambda: self.now
        self.tokens.http = self.fake
        self.broker.forge_issues = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)
        self.broker.homes = types.SimpleNamespace(home_of=lambda business, repository, now: "forge" if repository.lower() == "example-org/app" else None)
        self.scope = Scope(["app"], issue=100001)
        self.asked = []

        def prove_pass(value, kind, now):
            self.asked.append((value, kind))
            return broker_mod.ProvenRun(types.SimpleNamespace(name="example"), "github", "example-org/agents", self.workflow, "4242", "1",
                                        {"repository": "example-org/agents"}, None, self.scope)
        self.broker.prove_pass = prove_pass
        self.workflow = "work.yml"

    def ask(self, **changes):
        data = {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 100001, "text": "hi", **changes}
        return self.broker.handle("POST", forgewrites.ISSUE_ROUTE, {"authorization": "Bearer " + "P" * 43}, "192.0.2.61", json.dumps(data).encode())

    def test_a_pass_writes_on_its_own_ticket_again_and_again(self):
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.ask(key="b" * 64)[0], 200, "a pass is good many times: nothing to spend")
        self.assertEqual(self.asked[0], ("P" * 43, "forge_issue"))
        self.assertEqual(self.ask(key="c" * 64, issue=100002), (409, {"error": "out_of_scope"}), "outside its scope: never written")

    def test_a_scope_not_of_its_workflows_shape_is_refused(self):
        self.workflow, self.scope = "schedule.yml", Scope(["app"], issue=100001)
        self.assertEqual(self.ask()[0], 403, "a schedule naming an issue to pass the engine-authorship check")
        self.workflow, self.scope = "work.yml", Scope(["app"])
        self.assertEqual(self.ask()[0], 403, "a work run with repositories alone")


class Logs(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.forge_dir, "example", "log_token"), "w", encoding="ascii") as handle:
            handle.write(test_forge_log.TOKEN + "\n")
        self.fake = test_forge_log.Forge()
        self.fake.tasks = [{"id": 300, "status": "failure", "head_sha": "c" * 40}, {"id": 301, "status": "failure", "head_sha": "e" * 40},
                           {"id": 302, "status": "failure", "head_sha": "f" * 40}]
        self.fake.private["example-org/app"] = True
        original = self.fake.__call__

        def call(method, url, headers, body, timeout):
            path = url.split("/api/v1", 1)[1].split("?", 1)[0]
            if path.endswith("/pulls"):
                work = {"full_name": "example-org-work/app"}
                return 200, json.dumps([{"number": 100003, "head": {"ref": "agent/issue-100001", "sha": "c" * 40, "repo": work}},
                                        {"number": 100004, "head": {"ref": "agent/issue-9", "sha": "d" * 40, "repo": work}},
                                        {"number": 100006, "head": {"ref": "agent/issue-100001", "sha": "f" * 40, "repo": {"full_name": "somebody/app"}}}]).encode()
            if path.endswith("/pulls/100003/commits"):
                return 200, json.dumps([{"sha": "b" * 40}, {"sha": "c" * 40}]).encode()
            if path.endswith("/pulls/100003"):
                self.single += 1
                return 200, json.dumps({"number": 100003, "head": {"ref": "agent/issue-100001", "sha": "c" * 40, "repo": {"full_name": "example-org-work/app"}}}).encode()
            return original(method, url, headers, body, timeout)
        self.single = 0
        self.tokens.http = call
        self.reader = test_forge_log.Reader()
        self.logs = forgelogs.ForgeLogs(self.tokens, self.forge_dir, post=self.reader)
        self.held = {}
        self.logs.candidates = lambda method, path, business, body: (200, self.held.get(body["sha"], {"schema": 1, "found": False, "holds": []}))

    def tail(self, task, scope):
        return self.logs.tail("example", "example-org/app", task, 8192, caller_public=False, scope=scope)

    def test_a_work_run_reads_its_own_pull_requests_logs_and_its_candidates(self):
        own = Scope(["app"], issue=100001)
        self.assertEqual(self.tail(300, own)[1], "log", "its pull request's head")
        self.assertEqual(self.tail(301, own), (None, "out_of_scope"), "not its commit, no candidate")
        # Green alone, red in the line: a candidate of the lane that held its pull request, at an older head.
        self.held["e" * 40] = {"schema": 1, "found": True, "holds": [{"number": 100004, "head": "d" * 40}, {"number": 100003, "head": "b" * 40}]}
        self.assertEqual(self.tail(301, own)[1], "log")
        # A candidate that held another run's change only.
        self.held["f" * 40] = {"schema": 1, "found": True, "holds": [{"number": 100004, "head": "d" * 40}]}
        self.assertEqual(self.tail(302, own), (None, "out_of_scope"))
        self.assertEqual(self.logs.refused, {"out_of_scope": 2})

    def test_a_review_run_reads_its_pull_request_by_number_in_one_call(self):
        cost = {}
        found = self.logs.tail("example", "example-org/app", 300, 8192, caller_public=False, scope=Scope(["app"], pull=100003), cost=cost)
        self.assertEqual(found[1], "log")
        self.assertEqual((self.single, cost), (1, {"pull_reads": 2}), "the pull request and its commits: never the repository's list")
        self.assertEqual(self.logs.tail("example", "example-org/app", 301, 8192, caller_public=False, scope=Scope(["app"], pull=100003)), (None, "out_of_scope"))

    def test_a_work_runs_reads_are_counted(self):
        cost = {}
        self.logs.tail("example", "example-org/app", 300, 8192, caller_public=False, scope=Scope(["app"], issue=100001), cost=cost)
        self.assertEqual(cost, {"pull_reads": 2}, "one page of the list and its pull request's commits")

    def test_a_fix_runs_own_head_tested_in_the_working_copy(self):
        """Its pull request's head ran in the working copy: read there, by the same pull requests' heads."""
        self.fake.private["example-org-work/app"] = True
        self.fake.repo_tasks["example-org-work/app"] = [{"id": 500, "status": "failure", "head_sha": "c" * 40}, {"id": 501, "status": "failure", "head_sha": "d" * 40}]
        own = Scope(["app"], issue=100001)
        self.assertEqual(self.tail(500, own)[1], "log")
        self.assertEqual(self.reader.asks[-1][2]["repo"], "example-org-work/app")
        self.assertEqual(self.tail(501, own), (None, "out_of_scope"), "another run's change")

    def test_a_schedule_reads_its_repositories_alone(self):
        self.assertEqual(self.tail(301, Scope(["app"]))[1], "log")
        self.assertEqual(self.tail(301, Scope(["web"])), (None, "out_of_scope"))


if __name__ == "__main__":
    unittest.main()
