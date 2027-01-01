"""A review's verdict from the lab forge through the broker, and what a
commit's reviews say (docs/security.md, "A verdict from the lab forge").

What these tests hold: only a pass of the kind `verdict` writes one, a review run names
nothing the broker or the store knows itself, and a question is answered for
what the asker is about, from its own control repository's reviews.

Run: python3 -m unittest discover -s broker/tests -v
"""

import copy
import dataclasses
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgetokens  # noqa: E402
import queuepod  # noqa: E402
import runpass  # noqa: E402
import test_forge_identity as forge  # noqa: E402
import test_forge_pr as pulls  # noqa: E402
import test_queue_pod as queue  # noqa: E402
from test_broker import NOW, sign  # noqa: E402
from test_ledger_write import writer  # noqa: E402

setUpModule = forge.setUpModule
SHA, TRIAL = "a" * 40, "example-forge/trial-control"
SAID = {"schema": 1, "engine": "gate", "verdict": "approve", "risk": "low", "model": "big-model", "words": "- Fine."}
SHORT = {"schema": 1, "key": "forge:app!7", "sha": SHA}
LONG = {"schema": 1, "shas": [SHA], "repo": "app", "issue": 100007}


class Case(forge.ForgeCase):
    def setUp(self):
        super().setUp()
        config = copy.deepcopy(forge.FORGE)
        config["repositories"].append({**copy.deepcopy(config["repositories"][0]), "repository": TRIAL})
        self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
        self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (None, "ok")))
        self.status, self.says = 200, {"schema": 1, "result": "kept", "key": "forge:app!7", "sha": SHA, "line": {}}

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
            return self.status, json.dumps(self.says).encode()
        self.broker.sessions.send = send
        self.value = self.give()

    def give(self, repository=forge.REPO, kinds=("verdict",), workflow="review-report.yml", run="41", scope=runpass.Scope(("app",), 100007, 7)):
        return self.broker.run_passes.give("example", "forge", repository, workflow, run, "1", NOW, kinds, scope)[0]

    def reason(self) -> str:
        return [line for line in self.lines if line.get("decision") in ("refused", "unavailable")][-1]["reason"]


class Verdict(Case):
    def test_written_by_the_run_s_own_pass_and_stamped(self):
        for value, other in ((self.value, None), (self.give(TRIAL), TRIAL)):
            status, answer = self.post(broker.VERDICT_WRITE_ROUTE, SAID, value)
            self.assertEqual((status, json.loads(answer) if isinstance(answer, bytes) else answer), (200, self.says))
            self.assertTrue(self.calls[-1]["url"].endswith("/v1/ledger/verdict/keep"))
            self.assertEqual(self.calls[-1]["headers"]["Session-Tenant"], "example")
            self.assertEqual(self.calls[-1]["body"], {"schema": 1, "said": SAID, "writer": {"workflow": "review-report.yml", "run": 41, "place": "forge", "repository": other}})

    def test_nothing_a_run_may_not_say_and_no_other_way_to_prove_itself(self):
        for name in ("writer", "repository", "repo", "issue", "subject", "pull", "sha", "run", "said"):
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, {**SAID, name: 1}, self.value)[0], 400, name)
        for token in (self.token(forge.run()), sign(writer()), self.give(kinds=("ledger",), scope=None), self.give(kinds=("ledger_read",), scope=None), self.give(kinds=("forge_read", "forge_issue")), "x" * 43):
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, SAID, token)[0], 403)
        self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": "runs", "lines": [forge.MINE], "interval": {"source": "store", "from": "2026-12-20T00:00:00Z"}}, self.value)[0], 403)
        self.assertEqual((self.post(broker.VERDICT_WRITE_ROUTE, {"schema": 2}, self.value)[0], self.broker.handle("GET", broker.VERDICT_WRITE_ROUTE, {}, "192.0.2.9", b"")[0]), (400, 405))
        self.assertEqual(self.calls, [], "nothing reached the store")
        self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (json.dumps({"answer": {"id": 41, "status": "success"}}).encode(), "ok")))
        self.broker.clock = lambda: NOW + 600
        self.assertEqual((self.post(broker.VERDICT_WRITE_ROUTE, SAID, self.value)[0], self.reason()), (403, "run_over"))

    def test_the_store_s_no_is_said_as_it_is(self):
        for why, status in (("not_started", 403), ("not_here", 409), ("differs", 409), ("something", 502)):
            self.status, self.says = 409, {"error": why}
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, SAID, self.value)[0], status, why)
        self.status = 503
        self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, SAID, self.value)[0], 503)

    def test_a_kind_for_the_last_run_of_a_review_and_of_a_work_run_alone(self):
        self.assertEqual(broker.CHAIN_PASS_ASKERS["verdict"], ("review-report.yml", "work-finish.yml"))
        ask = {"schema": 1, "kinds": ["verdict"], "scope": {"repos": ["app"], "issue": 7, "pull": 7, "subject": None}}
        self.assertEqual(self.post(broker.LEDGER_PASS_ROUTE, ask, sign(writer()))[0], 403)
        self.assertEqual(broker.PASS_ASKERS["verdict"], (), "nor a run on the forge that no chain started")

    def test_a_run_asks_about_its_own_ticket_and_pull_request(self):
        for value, other in ((self.value, None), (self.give(TRIAL), TRIAL)):
            for ask in (SHORT, LONG, {**{k: v for k, v in LONG.items() if k != "issue"}, "pull": 7}):
                self.assertEqual(self.post(broker.VERDICT_ROUTE, ask, value)[0], 200, ask)
                self.assertEqual((self.calls[-1]["url"].rsplit("/v1", 1)[1], self.calls[-1]["body"]), ("/ledger/verdict", {**ask, "repository": other}))
        sent = len(self.calls)
        for bad in ({**SHORT, "key": "forge:app!8"}, {**SHORT, "key": "forge:web!7"}, {**LONG, "issue": 8}, {**LONG, "repo": "web"}, {**LONG, "pull": 7, "issue": 8}, {"schema": 1, "shas": [SHA], "repo": "app"},
                    {"schema": 1, "shas": [SHA], "repo": "app", "subject": "plane:AB-1"}, {"schema": 1, "shas": [SHA], "repo": "app", "subject": None}):
            self.assertEqual(self.post(broker.VERDICT_ROUTE, bad, self.value)[0], 403, bad)
        for repository in (TRIAL, None):
            self.assertEqual(self.post(broker.VERDICT_ROUTE, {**SHORT, "repository": repository}, self.value)[0], 400)
        self.assertEqual(len(self.calls), sent)
        self.status, self.says = 409, {"error": "too_much"}
        self.assertEqual(self.post(broker.VERDICT_ROUTE, LONG, self.value)[0], 409)

    def test_a_work_run_names_the_commit_it_made(self):
        said = {**SAID, "sha": SHA, "pull": 9}
        self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, said, self.value)[0], 400)
        value = self.give(workflow="work-finish.yml", scope=runpass.Scope(("app",), 100007))
        self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, said, value)[0], 200)
        self.assertEqual((self.calls[-1]["body"]["said"], self.calls[-1]["body"]["writer"]["workflow"]), (said, "work-finish.yml"))
        for name in ("repo", "issue", "subject", "writer", "repository", "run"):
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, {**said, name: 1}, value)[0], 400, name)

    def test_a_limited_repository_s_verdicts_are_for_its_repositories(self):
        config = copy.deepcopy(forge.FORGE)
        config["repositories"].append({"repository": TRIAL, "branch": "main", "routes": {"ledger_pass": [".forgejo/workflows/work-finish.yml"]}, "only": {"kinds": ["work"], "repositories": ["sandbox"]}})
        self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
        said = {**SAID, "sha": SHA}
        for repo, status in (("sandbox", 200), ("app", 403)):
            value = self.give(TRIAL, workflow="work-finish.yml", scope=runpass.Scope((repo,), 7))
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, said, value)[0], status, repo)
            self.assertEqual(self.post(broker.VERDICT_ROUTE, {**LONG, "repo": repo, "issue": 7}, value)[0], status, repo)
        self.assertEqual(self.reason(), "outside_its_limit")

    def test_the_merge_queue_asks_about_its_repositories_and_whose_reviews_is_not_its_word(self):
        config = copy.deepcopy(forge.FORGE)
        config["repositories"] += [{"repository": name, "branch": "main", "routes": {"ledger_pass": [".forgejo/workflows/review-report.yml"]}} for name in (TRIAL, "Example-Org/Third-Control")]
        self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
        own = forge.REPO.split("/")[1]
        self.pod = queuepod.QueuePod("example", ("app", own, "trial-control", "third-control"), "p", "UTC", (own, "trial-control"))
        with mock.patch.object(self.broker, "prove_queue_pod", side_effect=lambda _a, route, _n: self.pod if route == "verdict" else None):
            asks = lambda repo: ({**SHORT, "key": f"forge:{repo}!7"}, {**LONG, "repo": repo})
            for repo, whose in (("app", None), (own, None), ("trial-control", TRIAL)):
                for ask in asks(repo):
                    self.assertEqual(self.post(broker.VERDICT_ROUTE, ask, "a.b.c")[0], 200)
                    self.assertEqual(self.calls[-1]["body"]["repository"], whose, "each control repository lands on its own reviews, all else on the company's")
            sent = len(self.calls)
            self.pod = dataclasses.replace(self.pod, control_repositories=("trial-control",))
            for repo in (own, "third-control"):
                for ask in asks(repo):
                    self.assertEqual(self.post(broker.VERDICT_ROUTE, ask, "a.b.c")[0], 403, "one that is not named has no reviews, never another's")
            for word in (TRIAL, None):
                self.assertEqual(self.post(broker.VERDICT_ROUTE, {**SHORT, "repository": word}, "a.b.c")[0], 400, "whose is never the pod's word")
            self.assertEqual(len(self.calls), sent)
            self.assertEqual(self.post(broker.VERDICT_ROUTE, {**SHORT, "key": "forge:web!7"}, "a.b.c")[0], 403)
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, SAID, "a.b.c")[0], 403)
        for why, status in ((broker.Refused("queue_no"), 403), (broker.Unavailable(), 503)):
            with mock.patch.object(self.broker, "prove_queue_pod", side_effect=why):
                self.assertEqual(self.post(broker.VERDICT_ROUTE, SHORT, "a.b.c")[0], status)
        self.assertIn("verdict", queue.SITE["routes"])


class ANoTakesTheYesBack(Case):
    """An earlier run's yes stands on the forge as the reviewer ghost's approval, and the lane may land on it. A later review's no of the
    same commit is a line in the store and a comment, which the lane doesn't read there: so the broker dismisses that approval."""
    NO = {**SAID, "verdict": "request_changes"}

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        os.mkdir(os.path.join(folder.name, "example"))
        for name, value in (("username", "forge-engine"), ("password", "Pw" * 12)):
            with open(os.path.join(folder.name, "example", name), "w") as file:
                file.write(value + "\n")
        owner = forge.REPO.split("/")[0]
        self.home, work = f"{owner}/app", f"{owner}-work/app"
        names = mock.patch.multiple(pulls, HOME=self.home, WORK=work)
        names.start()
        self.addCleanup(names.stop)
        self.there = pulls.Forge()
        self.tokens = forgetokens.ForgeTokens({"example": "https://forge.example.org"}, folder.name, http=self.there)
        self.tokens.read = lambda *_a: (None, "ok")          # is that run over: nobody here knows
        self.broker.egress = mock.Mock(forge=self.tokens)
        self.pull = self.there.open("ghost-builder", "agent/issue-7", work, self.home)
        self.says = {**self.says, "key": f"forge:app!{self.pull['number']}", "sha": pulls.A}
        self.said(1, "ghost-reviewer", pulls.A)

    def said(self, number, who, sha, state="APPROVED"):
        self.pull["reviews"].append({"id": number, "user": {"login": who}, "state": state, "commit_id": sha, "stale": False, "dismissed": False, "official": True})

    def stands(self):
        return [r["id"] for r in self.pull["reviews"] if not r["dismissed"]]

    def test_whichever_run_said_it(self):
        work = self.give(workflow="work-finish.yml", scope=runpass.Scope(("app",), 100007))
        for name, said, value in (("a review", self.NO, self.value), ("a review of a limited control repository", self.NO, self.give(TRIAL)),
                                  ("an approval at more than low risk", {**SAID, "risk": "medium"}, self.value), ("a work run", {**self.NO, "sha": pulls.A, "pull": 9}, work)):
            with self.subTest(name):
                self.pull["reviews"].clear()
                self.said(1, "ghost-reviewer", pulls.A), self.said(2, "ghost-reviewer", pulls.B), self.said(3, "the-owner", pulls.A), self.said(4, "ghost-reviewer", pulls.A)
                self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, said, value)[0], 200)
                self.assertEqual(self.stands(), [2, 3], "its own approvals of that commit, and nobody else's or another commit's")

    def test_a_yes_and_a_reviewer_that_was_away_take_nothing_back(self):
        for said in (SAID, {**SAID, "verdict": "unavailable", "risk": "unknown", "model": "", "error": "timeout"}):
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, said, self.value)[0], 200)
        self.assertEqual((self.stands(), self.there.calls), ([1], []))

    def test_one_the_store_did_not_keep_takes_nothing_back(self):
        self.status, self.says = 409, {"error": "not_started"}
        self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, self.NO, self.value)[0], 403)
        self.assertEqual((self.stands(), self.there.calls), ([1], []))

    def test_a_forge_that_is_away_is_asked_again_and_the_run_is_not_told_that_all_is_well(self):
        for call in (("GET", ""), ("GET", "pulls"), ("POST", "pulls")):
            self.there.down = {call: 500}
            self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, self.NO, self.value)[0], 503, call)
            self.assertEqual(self.stands(), [1])
        self.there.down = {}
        self.says = {**self.says, "result": "duplicate"}
        self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, self.NO, self.value)[0], 200)
        self.assertEqual(self.stands(), [])

    def test_where_no_approval_can_stand_the_verdict_is_kept_as_ever(self):
        for name, says, mirror in (("no pull request yet", {"key": None}, False), ("one that is not there", {"key": "forge:app!9"}, False), ("its home is GitHub", {}, True)):
            with self.subTest(name):
                self.says, self.there.mirror = {**self.says, "key": f"forge:app!{self.pull['number']}", **says}, mirror
                self.assertEqual(self.post(broker.VERDICT_WRITE_ROUTE, self.NO, self.value)[0], 200)
                self.assertEqual(self.stands(), [1])
        self.broker.egress = None
        self.assertEqual(self.broker._refused_there(mock.Mock(), json.dumps(self.says).encode(), "192.0.2.9"), None)

    def test_a_commit_once_turned_down_is_not_approved_again(self):
        self.post(broker.VERDICT_WRITE_ROUTE, self.NO, self.value)
        said, _ = self.tokens.pr("example", self.home, {"action": "land", "repo": "app", "number": self.pull["number"], "head": pulls.A, "approval": "ok"})
        self.assertEqual((said, self.stands()), ({"state": "taken_back"}, []))


if __name__ == "__main__":
    unittest.main()
