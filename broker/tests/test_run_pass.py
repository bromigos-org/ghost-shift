"""A run's pass (runpass.py; docs/security.md, "A run's pass").

What these tests hold:

  * a job of work.yml, review.yml, schedule.yml or the desk's two in the `agents` environment,
    or a listed file's run on the forge, gets one, each identity token once;
    nobody else, and no pass brings another (`Give`);
  * a pass writes its own run's lines of its workflow's ledgers, many times,
    with the writer stamped from the pass, and nothing it is asked for in the
    body; it opens no other route of the broker (`Use`);
  * after "Re-run failed jobs" it writes for the attempt GitHub says is going on,
    and for no other (`LaterAttempt`);
  * a pass opens the routes of its own kinds alone, carries what its run is about,
    and but for ledger lines ends with its run (`Kinds`, `Ends`);
  * it survives a restart, ends at its time, is refused when unknown or when
    its business or repository is no longer configured, and is in no log and
    not in the state file (`Life`).

Run: python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgereads  # noqa: E402
import runchain  # noqa: E402
import runpass  # noqa: E402
import state as broker_state  # noqa: E402
import test_broker  # noqa: E402
import test_forge_identity as forge  # noqa: E402
import test_run_chain as chains  # noqa: E402
from test_broker import NOW, REVIEW, SCHEDULE, WORK, sessions_claims, sign, tick_claims  # noqa: E402
from test_ledger_write import INTERVAL, LINE, Base, writer  # noqa: E402

DESK = WORK.replace("work.yml", "desk.yml")
BODY = {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": INTERVAL}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


# The files of every chain's steps, by where they run.
_STEPS = [step for chain in broker.runchain.CHAINS.values() for step in chain.steps.values()]
HOME_FILES, ROOM_FILES = sorted({s.workflow for s in _STEPS if s.place == "home"}), {s.workflow for s in _STEPS if s.place == "room"}


class PassCase(Base):
    def give(self, token=None):
        status, answer = self.post(broker.LEDGER_PASS_ROUTE, b"", token or sign(writer()))
        return status, answer.get("pass") if isinstance(answer, dict) else None

    def write(self, value, **changes):
        return self.post(broker.LEDGER_WRITE_ROUTE, dict(BODY, **changes), value)[0]


class Give(PassCase):
    def test_to_a_clean_job_of_the_workflows_each_token_once(self):
        for workflow in (WORK, REVIEW, SCHEDULE, DESK, WORK.replace("work.yml", "desk-finish.yml")):
            token = sign(writer(workflow))
            status, value = self.give(token)
            self.assertEqual(status, 200, workflow)
            self.assertRegex(value, r"\A[A-Za-z0-9_-]{43}\Z")
            self.assertEqual(self.give(token)[0], 403, "replayed")
        self.assertEqual(self.post(broker.LEDGER_PASS_ROUTE, {"run": 5}, sign(writer()))[0], 400, "the body says nothing of whose it is")

    def test_to_nobody_else(self):
        for label, token in {"the desk's model": writer(DESK, environment="agent-account-1"), "the desk's offer": writer(WORK.replace("work.yml", "desk-prepare.yml")), "the tick": tick_claims(), "the session store's run": sessions_claims(),
                             "a model's job": {k: v for k, v in writer().items() if k != "environment"}, "an account's job": writer(environment="agent-account-1"),
                             "a push": writer(event_name="push"), "github's runners": writer(runner_environment="github-hosted"),
                             "called from another": writer(workflow_ref=REVIEW)}.items():
            self.assertEqual(self.give(sign(token))[0], 403, label)
        _status, value = self.give()
        self.assertEqual(self.give(value)[0], 403, "a pass brings no pass")
        self.assertEqual(self.broker.handle("POST", broker.LEDGER_PASS_ROUTE, {}, "192.0.2.13", b"")[0], 403)
        self.assertEqual(self.broker.handle("GET", broker.LEDGER_PASS_ROUTE, {"authorization": f"Bearer {sign(writer())}"}, "192.0.2.13", b"")[0], 405)


class Use(PassCase):
    def test_many_times_the_writer_from_the_pass(self):
        _status, value = self.give(sign(writer(run_attempt="2")))
        for _ in range(3):
            self.assertEqual(self.write(value), 200)
        sent = self.calls[-1]["body"]
        self.assertEqual((sent["writer"], sent["pass"]), ({"workflow": "work.yml", "run": 999401}, {"place": "github", "repo": "agents", "attempt": 2}))
        for body in ({"writer": {"workflow": "tick.yml", "run": 1}}, {"pass": {"place": "forge", "repo": "agents", "attempt": 1}}):
            self.assertEqual(self.write(value, **body), 400, "never from the body")
        self.assertEqual(self.write(sign(writer())), 200, "an identity token as before")
        self.assertNotIn("pass", self.calls[-1]["body"])

    def test_its_workflow_s_ledgers_only_and_no_other_route(self):
        _status, value = self.give(sign(writer(REVIEW)))
        self.assertEqual((self.write(value), self.write(value, ledger="accounts"), self.write(value, ledger="waits")), (200, 200, 403))
        _status, seat = self.give(sign(writer(DESK)))
        self.assertEqual((self.write(seat), self.write(seat, ledger="accounts"), self.write(seat, ledger="github_spend")), (200, 403, 403), "the desk writes its seat's line alone")
        sent = len(self.calls)
        for method, path, body in (("POST", broker.LEDGER_SOURCE_ROUTE, {"schema": 1, "ledger": "accounts", "source": "github"}), ("POST", "/v1/sessions/ledger", BODY),
                                   ("POST", "/v1/sessions/ledger/read", {"schema": 1, "ledger": "accounts", "months": ["2026-12"]}),
                                   ("POST", "/v1/sessions/runs/read", {}), ("POST", "/v1/feed", {}), ("GET", "/v1/lead/pending", {}), ("POST", "/v1/ticket", {}),
                                   ("POST", "/v1/token", {}), ("POST", "/v1/schedule/token", {}), ("POST", "/v1/schedule/ticket", {})):
            status = self.broker.handle(method, path, {"authorization": f"Bearer {value}"}, "192.0.2.13", json.dumps(body).encode())[0]
            self.assertIn(status, (400, 403, 404), path)
        self.assertEqual(len(self.calls), sent, "nothing reached the store")
        with self.assertRaises(broker.Refused) as refused:
            self.broker.prove_writer(value, "ledger_pass", NOW)
        self.assertEqual(refused.exception.reason, "not_a_pass_route")


class LaterAttempt(PassCase):
    """"Re-run failed jobs" starts the writer job again with the first attempt's pass: the job that asked for it does not run again."""

    def setUp(self):
        super().setUp()
        self.over, self.why_not, self.asked, self.going = 1, "run_over", [], 2

        def send(url, headers, body, timeout):
            body = json.loads(body)
            self.calls.append({"url": url, "body": body})
            refused = "pass" in body and body["pass"]["attempt"] <= self.over
            return 200, json.dumps({"schema": 1, "ledger": body["ledger"], "results": [
                {"key": line["key"], **({"result": "refused", "why": self.why_not} if refused else {"result": "kept", "seq": 1})} for line in body["lines"]]}).encode()
        self.broker.sessions = broker.SessionsRelay(self.broker.sessions.url, self.relay_file, send)

        def running(business, repository, run_id):
            self.asked.append((business, repository, run_id))
            return self.going
        self.broker.run_attempts = type("Attempts", (), {"running": staticmethod(running)})()

    def said(self, value):
        status, answer = self.post(broker.LEDGER_WRITE_ROUTE, BODY, value)
        self.assertEqual(status, 200)
        return (json.loads(answer) if isinstance(answer, bytes) else answer)["results"][0]["result"], [call["body"]["pass"]["attempt"] for call in self.calls]

    def test_its_lines_are_kept_once_github_says_it_is_going_on(self):
        _status, value = self.give()
        self.assertEqual(self.said(value), ("kept", [1, 2]))
        self.assertEqual({line["key"] for call in self.calls for line in call["body"]["lines"]}, {LINE["key"]}, "the same key: never twice")
        self.assertEqual([(business, int(run)) for business, _repository, run in self.asked], [("example", 999401)])
        self.assertEqual(self.said(value), ("kept", [1, 2, 2]), "it is that attempt's pass now, and nobody is asked again")
        self.assertEqual(len(self.asked), 1)

    def test_a_line_that_names_the_attempt(self):
        self.why_not = "wrong_attempt"
        _status, value = self.give()
        self.assertEqual(self.said(value)[0], "kept")

    def test_no_attempt_going_on_none_later_or_nobody_to_ask(self):
        for going in (0, 1):
            self.going, self.calls[:] = going, []
            _status, value = self.give()
            self.assertEqual(self.said(value), ("refused", [1]), going)
        self.broker.run_attempts, self.calls[:] = None, []
        self.assertEqual(self.said(value), ("refused", [1]))

    def test_another_refusal_asks_nothing(self):
        self.why_not = "wrong_writer"
        _status, value = self.give()
        self.assertEqual((self.said(value)[0], self.asked), ("refused", []))

    def test_only_to_a_later_attempt_and_never_longer(self):
        passes = runpass.Passes()
        value, ends = passes.give("example", "github", "example-org/agents", "work.yml", "5", "2", NOW)
        passes.rebind(value, 1)
        self.assertEqual(passes.find(value, NOW).run_attempt, "2")
        passes.rebind(value, 3)
        self.assertEqual((passes.find(value, NOW).run_attempt, passes.find(value, NOW).expires), ("3", ends))
        passes.rebind("B" * 43, 3)
        self.assertEqual(len(passes), 1, "a pass nobody gave stays none")


SCOPE = {"repos": ["app", "web"], "issue": 7, "pull": None, "subject": None}


def asking(*kinds, **scope) -> dict:
    return {"schema": 1, "kinds": list(kinds), "scope": {**SCOPE, **scope}}


class KindCase(PassCase):
    """Asks as a run on the forge: one at GitHub gets the ledgers' kind alone (`AtGitHub`)."""

    def setUp(self):
        super().setUp()
        self.there = forge.moved_in(self)

    def ask(self, body, token=None):
        status, answer = self.post(broker.LEDGER_PASS_ROUTE, body, token or self.there())
        return status, answer.get("pass") if isinstance(answer, dict) else None

    def reason(self, call, *arguments) -> str:
        with self.assertRaises(broker.Refused) as refused:
            call(*arguments)
        return refused.exception.reason


class AtGitHub(PassCase):
    """A run at GitHub: a pass for its own ledger lines, and none for what lives on the lab's forge. No workflow there asks for one."""
    REASON = "not_for_a_run_at_github"

    def ask(self, workflow, *kinds, **claims):
        body = {"schema": 1, "kinds": list(kinds), "scope": None if kinds[0] in runpass.UNSCOPED else SCOPE}
        return self.post(broker.LEDGER_PASS_ROUTE, body, sign(writer(workflow, **claims)))

    def test_no_kind_but_the_ledgers(self):
        for workflow in (WORK, REVIEW, SCHEDULE, DESK, DESK.replace("desk.yml", "desk-finish.yml")):
            for kind in runpass.KINDS:
                with self.subTest(workflow=workflow, kind=kind):
                    self.assertEqual(self.ask(workflow, kind)[0], 200 if kind == "ledger" else 403)
                    self.assertEqual(self.lines[-1]["reason"], "ok" if kind == "ledger" else self.REASON)
        self.assertEqual(self.ask(WORK, "forge_read", "forge_issue")[0], 403)
        self.assertEqual({held.kinds for held in self.broker.run_passes._held.values()}, {("ledger",)}, "none other was made")

    def test_the_log_names_the_run_that_asked_and_what_for(self):
        self.ask(SCHEDULE, "forge_tickets", "forge_issue")
        line = self.lines[-1]
        self.assertEqual((line["event"], line["decision"], line["reason"], line["kinds"]), ("sessions_ledger_pass", "refused", self.REASON, ["forge_tickets", "forge_issue"]))
        self.assertEqual((line["run_id"], line["business"], "schedule.yml" in line["workflow"]), ("999401", "example", True))

    def test_one_given_before_this_was_closed_opens_nothing(self):
        """The broker keeps its passes across a restart, so across the image that closed this."""
        repository = self.broker.settings.businesses[0].repository
        for kind in runpass.KINDS:
            with self.subTest(kind=kind):
                scope = None if kind in runpass.UNSCOPED else runpass.Scope(("app",), 7)
                value = self.broker.run_passes.give("example", "github", repository, "work.yml", "999401", "1", NOW, (kind,), scope)[0]
                if kind == "ledger":
                    self.assertEqual(self.write(value), 200)
                    continue
                with self.assertRaises(broker.Refused) as refused:
                    self.broker.prove_pass(value, kind, NOW)
                self.assertEqual((refused.exception.reason, refused.exception.claims["run_id"]), (self.REASON, "999401"))


class Kinds(KindCase):
    def test_each_opens_its_own_route_and_no_other(self):
        for kind in ("forge_read", "forge_issue", "forge_log"):
            _status, value = self.ask(asking(kind))
            run = self.broker.prove_pass(value, kind, NOW)
            self.assertEqual((run.business.name, run.place, run.workflow, run.run_id, run.spend), ("example", "forge", "work.yml", "41", None))
            self.assertEqual(run.scope, runpass.Scope(("app", "web"), 7, None, None))
            self.assertEqual(self.broker.prove_writer(value, kind, NOW), run)
            for other in runpass.KINDS:
                if other != kind:
                    self.assertEqual(self.reason(self.broker.prove_pass, value, other, NOW), "not_its_kind")
                    self.assertEqual(self.reason(self.broker.prove_writer, value, runpass.KINDS[other], NOW), "not_its_kind")
            self.assertEqual(self.write(value), 403, "no ledger line")
            for route in ("ledger_pass", "feed", "", None):
                self.assertEqual(self.reason(self.broker.prove_writer, value, route, NOW), "not_a_pass_route")
        _status, value = self.ask(b"")
        for kind in ("forge_read", "forge_issue", "forge_log"):
            self.assertEqual(self.reason(self.broker.prove_pass, value, kind, NOW), "not_its_kind", "a ledger pass opens nothing of the forge's")
        self.assertIsNone(self.broker.prove_pass(value, "ledger", NOW).scope)
        self.assertEqual(self.reason(self.broker.prove_pass, "A" * 43, "forge_read", NOW), "unknown_pass")
        self.assertEqual(self.reason(self.broker.prove_pass, sign(writer()), "forge_read", NOW), "unknown_pass", "an identity token is none")

    def test_several_in_one_but_the_ledgers_and_an_identity_token_as_before(self):
        _status, value = self.ask(asking("forge_log", "forge_issue"))
        self.assertEqual([self.broker.prove_pass(value, kind, NOW).scope.issue for kind in ("forge_issue", "forge_log")], [7, 7])
        self.assertEqual(self.ask(asking("ledger", "forge_issue"))[0], 400, "the ledgers' is one of its own: it ends otherwise")
        self.assertIsNone(self.broker.prove_writer(sign(writer()), "ledger_write", NOW).scope)

    def test_what_an_ask_may_say(self):
        for body in (asking("forge_read", repos=["App"]), asking("forge_read", issue=None), asking("forge_read", pull=12), asking("forge_issue", issue=None, subject="plane:APP-7"),
                     {"schema": 1, "kinds": ["ledger"], "scope": None}):
            self.assertEqual(self.ask(body)[0], 200, body)
        for body in ({**asking("forge_read"), "schema": 2}, {**asking("forge_read"), "schema": True}, {**asking("forge_read"), "run": 5}, asking(), asking("forge_write"),
                     asking("forge_read", "forge_read"), asking("ledger"), {"schema": 1, "kinds": ["forge_read"], "scope": None}, {"schema": 1, "kinds": "forge_read", "scope": SCOPE},
                     asking("forge_read", repos=[]), asking("forge_read", repos=None), asking("forge_read", repos="app"), asking("forge_read", repos=["org/app"]), asking("forge_read", repos=[".."]),
                     asking("forge_read", repos=["app", "APP"]), asking("forge_read", repos=[f"r{n}" for n in range(101)]), asking("forge_read", issue=0), asking("forge_read", issue=True),
                     asking("forge_read", issue="7"), asking("forge_read", pull=10 ** 9), asking("forge_read", subject="APP-7"), asking("forge_read", more=1),
                     {"schema": 1, "kinds": ["forge_read"], "scope": {"repos": ["app"]}}, b"[1]", b"{", b'{"schema":1,"schema":1,"kinds":["ledger"],"scope":null}'):
            self.assertEqual(self.ask(body)[0], 400, body)
        self.assertEqual(self.broker.handle("POST", broker.LEDGER_PASS_ROUTE, {"authorization": f"Bearer {sign(writer())}"}, "192.0.2.13", json.dumps(asking("forge_read")).encode() + b" " * runpass.MAX_ASK_BYTES)[0], 400)
        self.assertEqual(self.broker.body_limit("POST", broker.LEDGER_PASS_ROUTE), runpass.MAX_ASK_BYTES)

    def test_a_kind_is_for_the_workflows_that_may_ask_for_it(self):
        with mock.patch.dict(broker.PASS_ASKERS, {"forge_issue": ("review.yml",)}):
            self.assertEqual((self.ask(asking("forge_read"))[0], self.ask(asking("forge_read", "forge_issue"))[0]), (200, 403))
            self.assertEqual(self.ask(asking("forge_issue"), self.there("review.yml"))[0], 200)
        self.assertEqual(set(broker.PASS_ASKERS), set(runpass.KINDS))
        self.assertEqual({kind: set(names) - {"work.yml", "review.yml", "schedule.yml"} for kind, names in broker.PASS_ASKERS.items()},
                         {"ledger": {*broker.FORGE_STEP_WRITERS, "desk.yml", "desk-finish.yml"}, "ledger_read": {"work-verify.yml", "work-finish.yml", "review-report.yml"}, "verdict": set(), "forge_read": set(), "forge_tickets": {"schedule-file.yml", "schedule-report.yml", *broker.DESK_RUN_FILES},
                          "forge_pulls": set(), "forge_code": set(), "forge_issue": {"schedule-file.yml", "schedule-report.yml", *broker.DESK_RUN_FILES}, "forge_log": set()})

    def test_the_scope_compares_names_as_the_forge_does_and_the_log_has_none_of_it(self):
        scope = runpass.Scope(("App",))
        self.assertEqual([scope.has(name) for name in ("app", "APP", "App", "web", "", None, "app/x")], [True, True, True, False, False, False, False])
        self.ask(asking("forge_read", repos=["secret-app"], subject="plane:APP-7"))
        (line,) = [entry for entry in self.lines if entry.get("event") == "sessions_ledger_pass"]
        self.assertEqual((line["decision"], line["kinds"], line["repos"]), ("given", ["forge_read"], 1))
        self.assertNotIn("secret-app", json.dumps(self.lines))

    def test_kept_across_a_restart_whole_or_not_at_all(self):
        _status, value = self.ask(asking("forge_read", "forge_log", pull=12, issue=None, subject="plane:APP-7"))
        _status, ledger = self.ask(b"")
        kept = json.loads(json.dumps(self.broker.run_passes.snapshot(NOW)))
        self.assertEqual(sorted(len(entry) for entry in kept["held"].values()), [7, 10], "a ledger pass is as the broker before this one wrote it")
        self.broker.run_passes = runpass.Passes()
        self.assertEqual(self.broker.run_passes.restore(kept, NOW), 2)
        found = self.broker.run_passes.find(value, NOW)
        self.assertEqual((found.kinds, found.scope), (("forge_read", "forge_log"), runpass.Scope(("app", "web"), None, 12, "plane:APP-7")))
        self.assertEqual(self.broker.run_passes.find(ledger, NOW).kinds, ("ledger",))
        entry = next(entry for entry in kept["held"].values() if len(entry) == 10)
        for bad in ([*entry[:7], ["forge_write"], *entry[8:]], [*entry[:8], None, None], [*entry[:8], {"repos": []}, None], entry[:8], entry[:9], [*entry[:7], [], *entry[8:]], entry + [1],
                    [*entry[:7], ["ledger"], *entry[8:]], [*entry[:7], ["ledger", "forge_log"], *entry[8:]], [*entry[:9], "public"], [*entry[:9], 1], [*entry[:9], 0]):
            self.assertEqual(runpass.Passes().restore({"held": {"a" * 64: bad}}, NOW), 0, bad)


    def test_whether_its_repository_is_public_as_github_signed_it(self):
        """A route may let a public repository's run read less (what it prints anyone reads): the pass carries what its token said.
        Only GitHub's token says it, so only a test can hold one."""
        held = mock.patch.object(broker, "GITHUB_PASS_KINDS", ("ledger", "forge_log"))
        held.start()
        self.addCleanup(held.stop)
        for said, public in (("public", True), ("private", False), ("internal", False), ("", None), ("other", None)):
            token = sign(writer(repository_visibility=said))
            self.assertIs(self.broker.prove_run(token, "ledger_pass", NOW).public, public)
            _status, value = self.ask(asking("forge_log"), sign(writer(repository_visibility=said)))
            self.assertIs(self.broker.prove_pass(value, "forge_log", NOW).public, public, said)
            kept = json.loads(json.dumps(self.broker.run_passes.snapshot(NOW)))
            self.broker.run_passes = runpass.Passes()
            self.broker.run_passes.restore(kept, NOW)
            self.assertIs(self.broker.prove_pass(value, "forge_log", NOW).public, public, "after a restart too")

    def test_scopes_never_fill_the_state_file_and_never_cost_a_ledger_pass(self):
        """The broker's stores share one file, which is not written at all past its size (state.py)."""
        passes = runpass.Passes()
        ledger = passes.give("example", "github", "example/agents", "work.yml", "1", "1", NOW)[0]
        wide = runpass.Scope(tuple(f"{'r' * 30}{n:02}" for n in range(99)), 7)
        self.assertIsNotNone(runpass.read_ask(json.dumps(asking("forge_read", repos=list(wide.repos))).encode()), "about as wide as an ask may be")
        given = [passes.give("example", "github", "example/agents", "work.yml", str(n), "1", NOW, ("forge_read",), wide)[0] for n in range(2, 700)]
        self.assertLess(len(json.dumps(passes.snapshot(NOW))), runpass.MAX_SCOPES + 300 * 700)
        self.assertGreater(len(passes), 300)
        self.assertIsNotNone(passes.find(ledger, NOW))
        self.assertEqual([passes.find(value, NOW) is not None for value in (given[0], given[-1])], [False, True], "the oldest went")
        full = runpass.Passes(most=2)
        ledgers = [full.give("example", "github", "example/agents", "work.yml", str(n), "1", NOW)[0] for n in range(3)]
        scoped = [full.give("example", "github", "example/agents", "work.yml", str(n), "1", NOW, ("forge_read",), runpass.Scope(("app",)))[0] for n in range(3)]
        self.assertEqual([full.find(value, NOW) is not None for value in ledgers + scoped], [False, True, True, False, True, True], "a table full of ledger passes loses none to one with a scope")
        again = runpass.Passes(most=2)
        self.assertEqual(again.restore(json.loads(json.dumps(full.snapshot(NOW))), NOW), 4)
        self.assertLess(runpass.MAX_SCOPES + runpass.MAX_PASSES * 400, broker_state.MAX_STATE_BYTES // 2)


class Ends(KindCase):
    """Every kind but `ledger`: asked at most every five minutes, and over when the store, or the forge, says so."""

    def setUp(self):
        super().setUp()
        self.runs, self.status = [], 200
        # How a run at GitHub ends, which the store says. Since no such run is given a kind that ends so, only a test can hold one.
        held = mock.patch.object(broker, "GITHUB_PASS_KINDS", ("ledger", "forge_read"))
        held.start()
        self.addCleanup(held.stop)

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
            return self.status, json.dumps({"schema": 1, "runs": self.runs}).encode()
        self.broker.sessions = broker.SessionsRelay(self.broker.sessions.url, self.relay_file, send)
        self.value = self.ask(asking("forge_read"), sign(writer()))[1]

    def test_with_its_run_as_the_store_kept_it(self):
        later = NOW + runpass.LOOK_SECONDS
        self.broker.prove_pass(self.value, "forge_read", later - 1)
        self.assertEqual(self.calls, [], "it was given a moment ago")
        for runs in ([], [{"id": 5, "status": "completed", "run_attempt": 1}], [{"id": 999401, "status": "in_progress", "run_attempt": 1}],
                     [{"id": 999401, "status": "completed", "run_attempt": 0}], [{"id": 999401, "status": "completed"}], ["x"], None):
            self.runs = runs
            self.broker.prove_pass(self.value, "forge_read", later)
            self.broker.prove_pass(self.value, "forge_read", later + 299)
            later += runpass.LOOK_SECONDS
        self.assertEqual(len(self.calls), 7, "once in five minutes")
        call = self.calls[-1]
        self.assertTrue(call["url"].endswith("/v1/runs/read"))
        self.assertEqual((call["body"], call["headers"]["Session-Tenant"]), ({"schema": 1, "repo": "agents", "ids": [999401]}, "example"))
        self.runs = [{"id": 999401, "status": "completed", "run_attempt": 1}]
        self.assertEqual(self.reason(self.broker.prove_pass, self.value, "forge_read", later), "run_over")
        self.assertEqual(self.reason(self.broker.prove_pass, self.value, "forge_read", later), "unknown_pass", "forgotten")

    def test_a_later_attempt_s_end_is_its_end(self):
        self.runs = [{"id": 999401, "status": "completed", "run_attempt": 2}]
        self.assertEqual(self.reason(self.broker.prove_pass, self.value, "forge_read", NOW + 300), "run_over")

    def test_no_answer_ends_nothing(self):
        self.runs, self.status = [{"id": 999401, "status": "completed", "run_attempt": 1}], 503
        self.broker.prove_pass(self.value, "forge_read", NOW + 300)

        def dead(*_a, **_k):
            raise broker.SessionsError("unreachable")
        self.broker.sessions = broker.SessionsRelay(self.broker.sessions.url, self.relay_file, dead)
        self.broker.prove_pass(self.value, "forge_read", NOW + 600)
        self.broker.sessions = broker.SessionsRelay()
        self.broker.prove_pass(self.value, "forge_read", NOW + 900)

    def test_who_comes_while_it_is_asked_waits_for_the_answer(self):
        self.runs, started, go, said = [{"id": 999401, "status": "completed", "run_attempt": 1}], threading.Event(), threading.Event(), []
        send = self.broker.sessions.send

        def slow(url, headers, body, timeout):
            self.assertLessEqual(timeout, 5)
            started.set()
            go.wait(10)
            return send(url, headers, body, timeout)
        self.broker.sessions = broker.SessionsRelay(self.broker.sessions.url, self.relay_file, slow)

        def use():
            try:
                self.broker.prove_pass(self.value, "forge_read", NOW + 300)
                said.append("taken")
            except broker.Refused as refused:
                said.append(refused.reason)
        users = [threading.Thread(target=use) for _ in range(3)]
        users[0].start()
        self.assertTrue(started.wait(10))
        for user in users[1:]:
            user.start()
        users[1].join(0.2)
        self.assertEqual(said, [], "nobody is let in meanwhile")
        go.set()
        for user in users:
            user.join(10)
        self.assertEqual((len(said), "taken" in said, len(self.calls)), (3, False, 1))

    def test_a_look_that_takes_too_long_or_loses_the_pass(self):
        def slow(_held):
            time.sleep(0.5)
            return True
        with mock.patch.object(runpass, "LOOK_WAIT", 0.05):
            self.assertFalse(self.broker.run_passes.ended(self.value, NOW + 300, slow), "nobody said")
            self.assertFalse(self.broker.run_passes.ended(self.value, NOW + 599, slow), "and nobody is asked again at once")
        self.assertIsNotNone(self.broker.run_passes.find(self.value, NOW))
        self.assertFalse(self.broker.run_passes.ended(self.value, NOW + 600, lambda _held: 1 / 0))
        passes = self.broker.run_passes
        self.assertTrue(passes.ended(self.value, NOW + 900, lambda _held: passes._drop(runpass._key(self.value))), "its place went to another while it was asked")

    def test_not_past_its_time_while_it_is_asked_and_only_so_many_at_once(self):
        end, passes = NOW + runpass.PASS_SECONDS, self.broker.run_passes
        self.assertFalse(passes.ended(self.value, end - 0.1, lambda _held: False), "good to its last moment")
        passes._looked.clear()
        self.assertTrue(passes.ended(self.value, end - 0.1, lambda _held: time.sleep(0.2)), "its time ended while its run was asked about")
        passes._looked.clear()
        go, asked = threading.Event(), []

        def stuck(_held):
            asked.append(1)
            go.wait(10)
        with mock.patch.object(runpass, "LOOK_WAIT", 0.01):
            for n in range(1, runpass.MAX_LOOKS + 4):
                self.assertFalse(self.broker.run_passes.ended(self.value, NOW + 300 * n, stuck))
        self.assertEqual(len(asked), runpass.MAX_LOOKS)
        go.set()

    def test_a_ledger_pass_asks_nobody_here(self):
        value = self.ask(b"")[1]
        self.broker.prove_pass(value, "ledger", NOW + 3600)
        self.assertEqual(self.calls, [])


class Forge(forge.ForgeCase):
    """A run of a file main's configuration lists for `ledger_pass`: the same, by the token the forge signed."""

    def setUp(self):
        super().setUp()
        config = copy.deepcopy(forge.FORGE)
        config["repositories"][0]["routes"]["ledger_pass"] = [forge.FILE]
        self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))

    def test_given_and_used(self):
        status, answer = self.post(broker.LEDGER_PASS_ROUTE, b"", self.token(forge.run(run_attempt="3")))
        self.assertEqual(status, 200)
        self.assertEqual((self.write(answer["pass"]), self.write(answer["pass"])), (200, 200))
        self.assertEqual((self.calls[-1]["body"]["writer"], self.calls[-1]["body"]["pass"]), ({"workflow": "work.yml", "run": 41, "place": "forge", "repository": None}, {"place": "forge", "repo": forge.REPO.split("/")[1], "attempt": 3}))
        self.broker.settings = broker.parse_config(json.dumps(test_broker.CONFIG))
        self.assertEqual((self.write(answer["pass"]), self.why()), (403, "unknown_repository"), "no forge in the configuration any more")

    def reason(self) -> str:
        return [entry for entry in self.lines if entry.get("decision") == "refused"][-1]["reason"]

    TRIAL, READ = "example-forge/trial-control", {"schema": 1, "ledger": "runs", "months": ["2026-12"], "after": 0}

    def trial(self, **changes) -> dict:
        """main's file of the company's other control repository there."""
        return forge.run(repository=self.TRIAL, sub=f"repo:{self.TRIAL}:ref:refs/heads/main", workflow_ref=f"{self.TRIAL}/{forge.FILE}@refs/heads/main", **changes)

    def both(self):
        config = copy.deepcopy(forge.FORGE)
        config["repositories"][0]["routes"]["ledger_pass"] = [forge.FILE]
        config["repositories"].append({**copy.deepcopy(config["repositories"][0]), "repository": self.TRIAL})
        self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
        self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (None, "ok")))

    def test_another_control_repository_s_lines_and_reads_are_its_own_by_the_token_alone(self):
        self.both()
        for claims, other in ((self.trial(), self.TRIAL), (forge.run(), None)):
            value = self.post(broker.LEDGER_PASS_ROUTE, b"", self.token(claims))[1]["pass"]
            self.assertEqual(self.write(value), 200)
            self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "work.yml", "run": 41, "place": "forge", "repository": other})
            status, _answer = self.post(broker.LEDGER_WRITE_ROUTE, dict(BODY, lines=[forge.MINE]), self.token(dict(claims, iat=NOW - 4)))
            self.assertEqual((status, self.calls[-1]["body"]["writer"]["repository"]), (200, other), "its identity token says the same")
            reads = self.post(broker.LEDGER_PASS_ROUTE, {"schema": 1, "kinds": ["ledger_read"], "scope": None}, self.token(dict(claims, iat=NOW - 3)))[1]["pass"]
            for _ in range(2):
                self.assertEqual(self.post(broker.LEDGER_READ_ROUTE, self.READ, reads)[0], 200)
                self.assertEqual(self.calls[-1]["body"], {**self.READ, **({"repository": other} if other else {})})
            self.assertTrue(self.calls[-1]["url"].endswith("/v1/ledger/read"))
            # Nobody names a repository, its own or another; and a pass that reads writes nothing, nor the other way round.
            sent = len(self.calls)
            for named in (self.TRIAL, forge.REPO, None):
                self.assertEqual(self.post(broker.LEDGER_READ_ROUTE, {**self.READ, "repository": named}, reads)[0], 400)
                for more in ({"repository": named}, {"writer": {"workflow": "work.yml", "run": 41, "repository": named}}):
                    self.assertEqual(self.post(broker.LEDGER_WRITE_ROUTE, {**BODY, **more}, value)[0], 400)
            self.assertEqual((self.write(reads), self.reason()), (403, "not_its_kind"))
            self.assertEqual((self.post(broker.LEDGER_READ_ROUTE, self.READ, value)[0], self.reason()), (403, "not_its_kind"))
            for path in ("/v1/sessions/runs/read", "/v1/sessions/ledger", broker.LEDGER_SOURCE_ROUTE, broker.LEDGER_PASS_ROUTE):
                self.assertIn(self.post(path, self.READ, reads)[0], (400, 403), path)
            self.assertEqual(len(self.calls), sent, "nothing reached the store")
        self.assertEqual(self.post(broker.LEDGER_READ_ROUTE, {**self.READ, "repository": self.TRIAL}, sign(tick_claims()))[0], 400, "not the tick either")

    def test_who_may_ask_for_a_pass_that_reads(self):
        self.both()
        ask = {"schema": 1, "kinds": ["ledger_read"], "scope": None}
        self.assertEqual((self.post(broker.LEDGER_PASS_ROUTE, ask, sign(writer()))[0], self.reason()), (403, "not_for_a_run_at_github"), "GitHub's jobs read with their own identity")
        for bad in (dict(ask, scope=SCOPE), dict(ask, kinds=["ledger_read", "ledger"]), dict(ask, kinds=["ledger_read", "forge_read"], scope=SCOPE)):
            self.assertEqual(self.post(broker.LEDGER_PASS_ROUTE, bad, self.token(self.trial()))[0], 400, bad)
        value = self.post(broker.LEDGER_PASS_ROUTE, ask, self.token(self.trial()))[1]["pass"]
        kept = json.loads(json.dumps(self.broker.run_passes.snapshot(NOW)))
        self.broker.run_passes = runpass.Passes()
        self.assertEqual(self.broker.run_passes.restore(kept, NOW), 1)
        self.assertEqual(self.post(broker.LEDGER_READ_ROUTE, self.READ, value)[0], 200, "kept across a restart")
        self.assertEqual(self.calls[-1]["body"]["repository"], self.TRIAL)
        self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (json.dumps({"answer": {"id": 41, "status": "success"}}).encode(), "ok")))
        self.broker.clock = lambda: NOW + 600
        self.assertEqual((self.post(broker.LEDGER_READ_ROUTE, self.READ, value)[0], self.reason()), (403, "run_over"))

    def test_a_run_reads_the_runs_kept_once_by_number_by_its_pass(self):
        """On the lab's forge they are all that proves a line one of GitHub's runs wrote: a ticket's bounds, a grant. Until 2026-12-25 the
        pass opened the ledgers alone, no such line counted there, and a ticket the lead started was held."""
        route, ask = "/v1/sessions/runs/read", {"schema": 1, "repo": "agents", "ids": [7, 8]}
        wants = {"schema": 1, "kinds": ["ledger_read"], "scope": None}
        def given(name, repository=forge.REPO, ago=7):
            file, config = f".forgejo/workflows/{name}", copy.deepcopy(forge.FORGE)
            config["repositories"][0]["routes"]["ledger_pass"] = [file]
            config["repositories"].append({**copy.deepcopy(config["repositories"][0]), "repository": self.TRIAL})
            self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
            self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (None, "ok")))
            claims = forge.run(repository=repository, workflow_ref=f"{repository}/{file}@refs/heads/main", sub=f"repo:{repository}:ref:refs/heads/main", iat=NOW - ago)
            return self.post(broker.LEDGER_PASS_ROUTE, wants, self.token(claims))[1]["pass"]
        every = [{"schema": 1, "repo": "agents", "since": "2026-12-25T00:00:00Z", "after": 0, "limit": 100, "jobs": True}, {"schema": 1, "repo": "agents"}, {**ask, "ids": None},
                 *({**ask, more: said} for more, said in (("jobs", True), ("jobs", False), ("since", "2026-12-25T00:00:00Z"), ("after", 0), ("limit", 1), ("runs", []), ("tenant", "other")))]
        self.assertLessEqual({"work.yml", "review.yml", "work-finish.yml", "review-report.yml"}, set(broker.PASS_ASKERS["ledger_read"]))
        for name in broker.PASS_ASKERS["ledger_read"]:
            value = given(name)
            self.assertEqual(self.post(route, ask, value)[0], 200, name)
            self.assertEqual(self.calls[-1]["body"], ask, "as it came")
            self.assertTrue(self.calls[-1]["url"].endswith("/v1/runs/read"))
            for body in every:
                sent, got = len(self.calls), self.post(route, body, value)[0]
                self.assertEqual((got, len(self.calls) - sent), (200, 1) if name == "schedule.yml" else (403, 0), (name, body))
            sent = len(self.calls)
            for other in ("app", "company/agents", self.TRIAL, self.TRIAL.split("/")[1], ""):
                self.assertEqual(self.post(route, {**ask, "repo": other}, value)[0], 400, other)
            self.assertNotEqual(self.post("/v1/sessions/runs", {"schema": 1, "repo": "agents", "runs": [{"id": 7}]}, value)[0], 200, "it keeps none")
            self.assertEqual(len(self.calls), sent, "nothing reached the store")
        # A run of another control repository: neither the company's runs nor, by its own name, any.
        value = given("work.yml", self.TRIAL)
        sent = len(self.calls)
        self.assertEqual((self.post(route, ask, value)[0], self.reason()), (403, "not_its_repository"))
        self.assertEqual(self.post(route, {**ask, "repo": self.TRIAL.split("/")[1]}, value)[0], 400)
        # A pass of another kind.
        self.both()
        writes = self.post(broker.LEDGER_PASS_ROUTE, b"", self.token(dict(self.trial(), iat=NOW - 5)))[1]["pass"]
        self.assertEqual((self.post(route, ask, writes)[0], self.reason()), (403, "not_its_kind"))
        # More numbers than the store takes: its refusal goes on as one, and never as an answer with no runs.
        value, sent = given("work.yml", ago=9), len(self.calls)
        with mock.patch.object(self.broker.sessions, "send", return_value=(400, b'{"error": "bad_request"}')) as store:
            self.assertEqual(self.post(route, {**ask, "ids": list(range(1, 2002))}, value)[0], 400)
        self.assertEqual((store.call_count, self.lines[-1].get("reason")), (1, "store_400"))
        # A pass whose day is over, and one whose run is.
        self.broker.clock = lambda: NOW + runpass.PASS_SECONDS + 1
        self.assertEqual(self.post(route, ask, value)[0], 403)
        self.broker.clock = lambda: NOW
        value = given("work.yml", ago=11)
        self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (json.dumps({"answer": {"id": 41, "status": "success"}}).encode(), "ok")))
        self.broker.clock = lambda: NOW + 600
        self.assertEqual((self.post(route, ask, value)[0], self.reason()), (403, "run_over"))
        self.assertEqual(len(self.calls), sent)

    def test_the_later_steps_of_a_run_read_as_its_first_does_in_any_control_repository(self):
        ask = {"schema": 1, "kinds": ["ledger_read"], "scope": None}
        self.assertEqual(broker.PASS_ASKERS["ledger_read"], ("work.yml", "review.yml", "schedule.yml", "work-verify.yml", "work-finish.yml", "review-report.yml"))
        for name, status in (("work.yml", 200), ("work-verify.yml", 200), ("work-finish.yml", 200), ("review-report.yml", 200), ("work-judge.yml", 403), ("work-decide.yml", 403), ("review-decide.yml", 403)):
            file, config = f".forgejo/workflows/{name}", copy.deepcopy(forge.FORGE)
            config["repositories"][0]["routes"]["ledger_pass"] = [file]
            config["repositories"].append({**copy.deepcopy(config["repositories"][0]), "repository": self.TRIAL})
            self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
            self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda *_a: (None, "ok")))
            for repository, other in ((forge.REPO, None), (self.TRIAL, self.TRIAL)):
                claims = forge.run(repository=repository, workflow_ref=f"{repository}/{file}@refs/heads/main", sub=f"repo:{repository}:ref:refs/heads/main", iat=NOW - 7)
                got, answer = self.post(broker.LEDGER_PASS_ROUTE, ask, self.token(claims))
                self.assertEqual(got, status, (name, repository))
                if status == 200:
                    self.assertEqual(self.post(broker.LEDGER_READ_ROUTE, self.READ, answer["pass"])[0], 200)
                    self.assertEqual(self.calls[-1]["body"].get("repository"), other)
                    self.assertEqual(self.write(answer["pass"]), 403, "it reads, and writes nothing")
        # GitHub's file of that name gets none: its `ledgers` job has an identity of its own.
        self.assertEqual(self.post(broker.LEDGER_PASS_ROUTE, ask, sign(writer()))[0], 403)

    def test_the_forge_s_own_files_write_there_alone_each_by_its_name(self):
        self.assertEqual(broker.FORGE_STEP_WRITERS, ("work-finish.yml", "review-report.yml", "schedule-file.yml", "schedule-report.yml"))
        for ledger, files in broker.LEDGER_WRITERS.items():
            self.assertEqual({step for step in files if step in broker.FORGE_STEPS}, {step for step, whole in broker.FORGE_STEPS.items() if whole in files}, ledger)
        for name in broker.FORGE_STEP_WRITERS:
            file, config = f".forgejo/workflows/{name}", copy.deepcopy(forge.FORGE)
            there = forge.run(workflow_ref=f"{forge.REPO}/{file}@refs/heads/main")
            self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
            self.assertEqual(self.post(broker.LEDGER_PASS_ROUTE, b"", self.token(there))[0], 403, "not listed for this repository")
            config["repositories"][0]["routes"].update(ledger_pass=[file], ledger_write=[file])
            self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
            value = self.post(broker.LEDGER_PASS_ROUTE, b"", self.token(there))[1]["pass"]
            ledger = next(ledger for ledger, files in broker.LEDGER_WRITERS.items() if name in files)
            self.assertEqual((self.write(value, ledger=ledger), self.calls[-1]["body"]["writer"]["workflow"]), (200, name))
            here = sign(writer(WORK.replace("work.yml", name)))
            self.assertEqual([self.post(route, body, here)[0] for route, body in ((broker.LEDGER_PASS_ROUTE, b""), (broker.LEDGER_WRITE_ROUTE, BODY))], [403, 403], "never on GitHub")

    def test_two_repositories_of_one_name_are_no_configuration(self):
        config = copy.deepcopy(forge.FORGE)
        config["repositories"].append({**copy.deepcopy(config["repositories"][0]), "repository": "another/Agents"})
        with self.assertRaises(ValueError):
            broker.parse_config(json.dumps(forge.configured(config)))

    def test_a_kind_and_its_end_by_the_forge_s_own_word(self):
        asked, said = [], {}
        self.broker.egress = mock.Mock(forge=mock.Mock(read=lambda business, read, http: (asked.append((business, read.kind, read.target)) or said.get("raw"), "ok")))
        _status, answer = self.post(broker.LEDGER_PASS_ROUTE, asking("forge_read"), self.token(forge.run()))
        for n, raw in enumerate((None, b"x", b"[]", b'{"schema":1,"answer":null}', b'{"answer":{"id":42,"status":"success"}}', b'{"answer":{"id":41,"status":"running"}}',
                                 b'{"answer":{"id":41,"status":"waiting"}}', b'{"answer":{"id":41,"status":"blocked"}}', b'{"answer":{"id":41,"status":"unknown"}}'), 1):
            said["raw"] = raw
            self.assertEqual(self.broker.prove_pass(answer["pass"], "forge_read", NOW + 300 * n).place, "forge", raw)
        self.assertEqual(set(asked), {("example", "run_read", f"repos/{forge.REPO}/actions/runs/41")})
        for status in ("success", "failure", "cancelled", "skipped"):
            _status, answer = self.post(broker.LEDGER_PASS_ROUTE, asking("forge_read"), self.token(forge.run(iat=NOW - 5 + len(asked))))
            said["raw"] = json.dumps({"answer": {"id": 41, "status": status}}).encode()
            with self.assertRaises(broker.Refused) as refused:
                self.broker.prove_pass(answer["pass"], "forge_read", NOW + 300)
            self.assertEqual(refused.exception.reason, "run_over", status)

    def test_that_read_is_the_broker_s_own(self):
        """Not on the list a job may ask from, and its answer held to the shape of a run."""
        read = forgereads.run_read(forge.REPO, "41")
        self.assertEqual(read.kind, "run_read")
        self.assertNotIn(read.kind, [kind for kind, _shape, _allowed in forgereads.READS], "its name is on no list a job may ask from")
        self.assertNotEqual(forgereads.parse({"schema": 1, "path": read.target}, forge.REPO.split("/", 1)[0]).kind, read.kind, "a job may ask for a run too, by its own right")
        self.assertIsNotNone(forgereads.answer(read.kind, 200, "", b'{"id":41,"status":"success"}'))
        self.assertIsNone(forgereads.answer(read.kind, 200, "", b'{"id":41}'))
        self.assertEqual(read.answers, (200,), "a run that is not there is no answer: nobody is asked a second time")
        with mock.patch.object(forgereads, "fetch") as fetch:
            broker._look_at_run("http://x", {})
        fetch.assert_called_once_with("http://x", {}, broker.PASS_LOOK_SECONDS)

    def test_not_for_a_file_not_listed_for_it_or_a_run_a_job_started(self):
        for claims in (forge.run(workflow_ref=f"{forge.REPO}/.forgejo/workflows/schedule.yml@refs/heads/main"), forge.run(actor="forgejo-actions"), forge.branch_copy()):
            self.assertEqual(self.post(broker.LEDGER_PASS_ROUTE, b"", self.token(claims))[0], 403)


class Chained(chains.ChainCase):
    """A chain's home run on the forge: it names no ticket, for it knows none; the store says what its chain began with."""

    def setUp(self):
        super().setUp()
        config = json.loads(json.dumps(forge.FORGE))
        config["model_repositories"] = [chains.ROOM]
        config["repositories"] = [{"repository": chains.REPO, "branch": "main", "routes": {"ledger_pass": [*chains.files_of("home", ("work", "schedule")), ".forgejo/workflows/tick.yml"]}}]
        self.broker.settings = broker.parse_config(json.dumps(forge.configured(config)))
        self.broker.sessions = broker.SessionsRelay("http://sessions.sessions.svc.cluster.local:8080/v1/append", __file__)

    def ask(self, kinds, scope, file="work.yml", **claims):
        self.tokens = getattr(self, "tokens", 0) + 1
        self.token = sign(chains.home_run(file, **{"iat": NOW - 200 + self.tokens, **claims}), key="forge", kid="forge-1")
        return self.again({"schema": 1, "kinds": kinds, "scope": scope})

    def again(self, body):
        status, answer = self.broker.handle("POST", broker.LEDGER_PASS_ROUTE, {"authorization": f"Bearer {self.token}"}, "192.0.2.9", json.dumps(body).encode())[:2]
        return status, answer.get("pass")

    def scope(self, value):
        return self.broker.run_passes.find(value, NOW).scope

    def about(self, step="prepare", file="work.yml", name="work app#7", **about):
        self.is_step(step, file)
        row = self.rows.says["runs"]
        self.rows.says["runs"] = lambda ask: {"runs": {n: tie and {**tie, "name": name, "about": about} for n, tie in row(ask)["runs"].items()}}

    def test_it_is_about_what_its_chain_began_with(self):
        self.about(repo="app", issue="7", subject="plane:APP-7")
        status, value = self.ask(["forge_read"], "chain")
        self.assertEqual((status, self.scope(value)), (200, runpass.Scope(("app",), 7, None, "plane:APP-7")))
        self.about("finish", "work-finish.yml", repo="app", issue="0")
        status, value = self.ask(["forge_read", "forge_issue"], "chain", "work-finish.yml")
        self.assertEqual((status, self.scope(value)), (200, runpass.Scope(("app",))))
        self.assertEqual(self.ask(["ledger"], None, "work-finish.yml")[0], 200)

    def test_never_about_what_it_says_itself(self):
        for scope in (SCOPE, {**SCOPE, "repos": ["app"]}):
            self.assertEqual(self.ask(["forge_read"], scope), (403, None))
        self.assertEqual(self.lines[-1]["reason"], "not_its_chain_s_scope")

    def test_a_row_without_a_repository_opens_nothing(self):
        for about in ({}, {"issue": "7"}, {"repo": None}, {"repo": ["app"]}):
            for step, file in (("prepare", "work.yml"), ("finish", "work-finish.yml")):
                self.about(step, file, **about)
                for scope in ("chain", SCOPE):
                    self.assertEqual(self.ask(["forge_read"], scope, file)[0], 403, (about, file, scope))

    def test_only_a_scheduled_job_s_chain_says_which_repositories(self):
        with mock.patch.dict(broker.runchain.HOME_KINDS, {"schedule.yml": "schedule"}):
            self.about("prepare", "schedule.yml", name="schedule doctor")
            self.assertEqual(self.ask(["forge_read"], "chain", "schedule.yml")[0], 403, "it began with none")
            status, value = self.ask(["forge_read"], {**SCOPE, "issue": None}, "schedule.yml")
            self.assertEqual((status, self.scope(value)), (200, runpass.Scope(("app", "web"))))
            for more in ({"issue": 7}, {"pull": 12}, {"subject": "plane:APP-7"}):
                self.assertEqual(self.ask(["forge_read"], {**SCOPE, "issue": None, **more}, "schedule.yml")[0], 403, "never a ticket or a pull request")
            self.about("prepare", "schedule.yml", name="schedule doctor", repo="app")
            self.assertEqual(self.ask(["forge_read"], {**SCOPE, "issue": None}, "schedule.yml")[0], 403, "one that began with a repository is held to it")

    def test_no_row_no_pass_and_a_store_that_does_not_answer_is_asked_again(self):
        good = self.rows.says["runs"]
        for says, status in ((None, 503), (lambda ask: {"runs": {n: None for n in ask["runs"]}}, 503)):
            self.rows.says["runs"] = says
            for kinds, scope in ((["forge_read"], "chain"), (["ledger"], None), (["forge_read"], SCOPE)):
                self.assertEqual(self.ask(kinds, scope)[0], status, kinds)
        self.rows.says["runs"] = good
        self.assertEqual(self.again({"schema": 1, "kinds": ["forge_read"], "scope": "chain"})[0], 200, "the same token: it was not spent")
        self.assertEqual(self.again({"schema": 1, "kinds": ["forge_read"], "scope": "chain"})[0], 403, "and now it is")

    def test_only_the_run_that_was_started_for_this_file_the_first_time(self):
        self.assertEqual(self.ask(["forge_read"], "chain", run_attempt="2")[0], 403)
        self.is_step("verify", "work-verify.yml")
        self.assertEqual(self.ask(["forge_read"], "chain")[0], 403)

    def test_a_kind_is_for_the_step_that_needs_it(self):
        self.assertEqual(self.ask(["forge_issue"], "chain")[0], 403)
        self.assertEqual(self.lines[-1]["reason"], "not_its_kind")
        for kind, files in broker.CHAIN_PASS_ASKERS.items():
            self.assertTrue(kind in runpass.KINDS or kind in ("forge_tickets", "forge_pulls", "forge_code"), "the parts of forge_read come with their routes")
            room, home = (set(chains.files_of(place, tuple(runchain.CHAINS))) for place in ("room", "home"))
            self.assertFalse({f".forgejo/workflows/{f}" for f in files} & (room - home), "never a file of the room alone")
        writes = ("work-finish.yml", "review-report.yml", "schedule-file.yml", "schedule-report.yml")
        self.assertEqual((broker.CHAIN_PASS_ASKERS["forge_issue"], broker.CHAIN_PASS_ASKERS["ledger"]), (writes, ("work.yml", *writes)))
        for file in writes:
            self.assertIn(file, broker.CHAIN_PASS_ASKERS["forge_tickets"], "who writes a ticket reads it")

    def test_from_github_or_without_a_chain_the_word_means_nothing(self):
        body = json.dumps({"schema": 1, "kinds": ["forge_read"], "scope": "chain"}).encode()
        self.assertEqual(self.broker.handle("POST", broker.LEDGER_PASS_ROUTE, {"authorization": f"Bearer {sign(writer())}"}, "192.0.2.9", body)[0], 400)
        self.assertEqual(self.ask(["forge_read"], "chain", "tick.yml")[0], 400, "no chain has the tick's own file")
        self.assertEqual(self.ask(["forge_read"], "chain", "schedule.yml")[0], 403, "the store has this run under another file")
        self.broker.run_chain = None
        self.assertEqual(self.ask(["forge_read"], "chain")[0], 400)
        self.assertEqual(self.ask(["forge_read"], SCOPE)[0], 200, "as before there were chains")

    def test_a_review_s_pull_request_is_in_its_chain_s_name(self):
        sha = "a" * 40
        scope = lambda name, **about: runpass.chain_scope("review", name, about)  # noqa: E731
        self.assertEqual(scope(f"review app#12 {sha}", repo="app", issue="0"), runpass.Scope(("app",), None, 12))
        self.assertEqual(scope(f"review app#12 {sha}", repo="App", subject=""), runpass.Scope(("App",), None, 12))
        for name in (f"review web#12 {sha}", f"review app#12 {sha} x", f"review app#0 {sha}", "review app#12", "work app#7", f"review app#12 {sha}\n", None):
            self.assertIsNone(scope(name, repo="app"), name)
        for about in ({}, {"repo": "../x"}, {"repo": 7}, {"repo": "app", "issue": "x"}, {"repo": "app", "issue": 7}, {"repo": "app", "subject": "plane:x"}):
            self.assertIsNone(runpass.chain_scope("review", f"review app#12 {sha}", about), about)


class Life(PassCase):
    def test_a_restart_its_end_and_a_configuration_without_its_repository(self):
        _status, value = self.give()
        kept = json.loads(json.dumps(self.broker.run_passes.snapshot(self.broker.clock())))
        self.assertNotIn(value, json.dumps(kept))
        self.assertNotIn(value, json.dumps(self.lines), "in no log line")
        self.broker.run_passes = runpass.Passes()
        self.assertEqual(self.write(value), 403, "one this broker never gave")
        self.assertEqual(self.broker.run_passes.restore(kept, self.broker.clock()), 1)
        self.assertEqual(self.write(value), 200)
        held = self.broker.settings
        self.broker.settings = replace(held, businesses=(replace(held.businesses[0], repository="example/other"), *held.businesses[1:]))
        self.assertEqual(self.write(value), 403)
        self.broker.settings = held
        passes, end = self.broker.run_passes, self.broker.clock() + runpass.PASS_SECONDS
        self.assertIsNotNone(passes.find(value, end - 1))
        self.assertIsNone(passes.find(value, end))
        self.assertEqual(runpass.Passes().restore(kept, end), 0)

    def test_restored_only_in_shape_and_never_longer_than_a_pass_lasts(self):
        good = ["example", "github", "example/agents", "work.yml", "5", "1", NOW + 60]
        for label, entry in {"longer": good[:-1] + [NOW + runpass.PASS_SECONDS + 1], "no end": good[:-1] + [True], "a place": ["example", "lab", *good[2:]],
                             "a run": good[:4] + ["x", "1", NOW + 60], "short": good[1:], "not a list": "x"}.items():
            self.assertEqual(runpass.Passes().restore({"held": {"a" * 64: entry}}, NOW), 0, label)
        self.assertEqual(runpass.Passes().restore({"held": {"a" * 64: good, "b": good}}, NOW), 1)
        for repository in ("Org/.github", "Org/-x", "org-1/A.b_c"):
            passes = runpass.Passes()
            value = passes.give("example", "github", repository, "work.yml", "5", "1", NOW)[0]
            again = runpass.Passes()
            again.restore(json.loads(json.dumps(passes.snapshot(NOW))), NOW)
            self.assertEqual(again.find(value, NOW).repository, repository, "whatever name the configuration takes")

    def test_full_the_oldest_goes(self):
        passes = runpass.Passes(most=2)
        values = [passes.give("example", "github", "example/agents", "work.yml", str(n), "1", NOW)[0] for n in (1, 2, 3)]
        self.assertEqual([passes.find(value, NOW) is not None for value in values], [False, True, True])

    def test_the_state_file_keeps_them(self):
        self.assertIs(broker.state_file(self.broker, "/nonexistent").stores["run_passes"], self.broker.run_passes)


if __name__ == "__main__":
    unittest.main()
