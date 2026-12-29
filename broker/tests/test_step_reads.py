"""A home step's second job reads what its run may, by the grant it took
(docs/security.md, "What the grant can do"): the schedule's reads and ledgers, held to
the routes the configuration lists for its workflow file, and to its try."""

import dataclasses
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import runchain  # noqa: E402
import ticks  # noqa: E402
from test_broker import FakeStore  # noqa: E402
from test_forge_identity import FORGE, REPO, configured, setUpModule  # noqa: E402,F401
from test_forge_schedule import KEEP, READS, TICKET  # noqa: E402
from test_run_chain import GRANT, ChainCase  # noqa: E402
from test_tick_switch import every_route  # noqa: E402

PREPARE, FILING = ".forgejo/workflows/schedule.yml", ".forgejo/workflows/schedule-file.yml"
LEDGERS = {"/v1/sessions/ledger/read": {"schema": 1, "ledger": "runs", "months": ["2026-12"], "after": 0},
           "/v1/sessions/runs/read": {"schema": 1, "repo": "agents", "ids": [1]},
           "/v1/sessions/improving/read": {}, "/v1/plane/item": {"schema": 1, "item": "APP-1"}}
LISTED = {"schedule_read": [PREPARE], "schedule_ticket": [PREPARE, FILING], "schedule_keep": [FILING], "ledger_read": [PREPARE]}


class StepReads(ChainCase):
    kinds = ("schedule",)

    def setUp(self):
        super().setUp()
        self.listed({**LISTED, "chain_show": ()})
        token_file = os.path.join(self.dir.name, "writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" + "0123456789abcdef" * 4 + "\n")
        self.store = FakeStore(answer=b'{"schema": 1}')
        self.broker.sessions = broker.SessionsRelay("http://session-store.session-store:8091/v1/append", token_file, self.store)
        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"], "queries": {"up": "up"}}), {"example"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=lambda url, timeout: b'{"status": "success", "data": {"resultType": "vector", "result": []}}',
                                                      clock=lambda: self.mono)
        self.rows.says["show"] = {"chains": [], "more": False, "kept": {}}
        self.on("prepare", "schedule.yml")

    def listed(self, routes):
        forge = self.settings.businesses[0].forge
        home = next(r for r in forge.repositories if r.repository == REPO)
        home.routes.update({name: tuple(files) for name, files in routes.items()})

    def on(self, step, file, **more):
        self.is_step(step, file, name="schedule shift-doctor", about={}, **more)

    def ask(self, route, body=None, grant=GRANT):
        before = len(self.lines)
        status = self.broker.handle("POST", route, {"authorization": f"Bearer {grant}"}, "192.0.2.9", json.dumps({"schema": 1} if body is None else body).encode())[0]
        said = [line for line in self.lines[before:] if "business" in line or line.get("decision") in ("refused", "unavailable")]
        return status, said[-1] if said else {}

    def test_a_ledger_read_goes_to_the_store_as_it_came(self):
        ask = LEDGERS["/v1/sessions/ledger/read"]
        self.assertEqual(self.ask("/v1/sessions/ledger/read", ask)[0], 200, self.lines[-1])
        self.assertTrue(self.store.calls[-1]["url"].endswith("/v1/ledger/read"))
        self.assertEqual((json.loads(self.store.calls[-1]["body"]), self.store.calls[-1]["headers"]["Session-Tenant"]), (ask, "example"))

    def test_a_step_of_another_control_repository_reads_its_own_ledgers_alone(self):
        """The word is the broker's, by the store's row of whose grant it is (docs/security.md, "Another control repository")."""
        route, ask = "/v1/sessions/ledger/read", LEDGERS["/v1/sessions/ledger/read"]
        self.broker.settings = dataclasses.replace(self.settings, businesses=tuple(dataclasses.replace(b, repository="example-org/the-company-s-own") for b in self.settings.businesses))
        self.assertEqual(self.ask(route, ask)[0], 200, self.lines[-1])
        self.assertEqual(json.loads(self.store.calls[-1]["body"]), {**ask, "repository": REPO})
        for named in (REPO, "example-org/the-company-s-own", None):
            self.assertEqual(self.ask(route, {**ask, "repository": named})[0], 400)
        self.assertEqual(len(self.store.calls), 1)

    def every(self):
        yield from ((route, None) for route in (*READS, TICKET, KEEP))
        yield from LEDGERS.items()

    def test_each_file_reads_what_it_is_listed_for_and_nothing_else(self):
        may = {("prepare", "schedule.yml"): {*READS, TICKET, *LEDGERS}, ("file", "schedule-file.yml"): {TICKET, KEEP}}
        for (step, file), routes in may.items():
            self.on(step, file)
            for route, body in self.every():
                with self.subTest(file=file, route=route):
                    status, line = self.ask(route, body)
                    if route in routes:
                        self.assertEqual((line.get("business"), line.get("run_id")), ("example", "41"), line)
                        # What this broker isn't set up for says so (404); a read the store answers is answered.
                        self.assertIn(status, (200,) if route.startswith("/v1/sessions/") or route == "/v1/observe" else (200, 400, 404), line)
                    else:
                        self.assertEqual((status, line.get("reason")), (403, "wrong_workflow"))

    def test_a_chain_about_a_ticket_reads_that_item_alone(self):
        asked = []

        class Plane:
            sites = {"example": None}

            def one(self, _business, identifier, sequence, *_rest):
                asked.append(f"{identifier}-{sequence}")
                return {"schema": 1, "projects": [{"items": [{}]}]}

        self.broker.plane = Plane()
        ask = lambda ref: self.ask("/v1/plane/item", {"ref": ref, "label": "ghost-ready"})  # noqa: E731
        for subject in ("APP-12", "plane:APP-12"):
            self.is_step("prepare", "schedule.yml", about={"repo": "app", "issue": "0", "subject": subject})
            self.assertEqual(ask("APP-12")[0], 200, self.lines[-1])
            for other in ("APP-1", "APP-120", "WEB-12"):
                self.assertEqual((ask(other)[0], ask(other)[1]["reason"]), (403, "not_its_item"), other)
        self.is_step("prepare", "schedule.yml", about={"repo": "app", "issue": "7", "subject": ""})
        self.assertEqual((ask("APP-7")[0], ask("APP-7")[1]["reason"]), (403, "not_its_item"), "an issue's chain names no item")
        self.assertEqual(asked, ["APP-12", "APP-12"])
        self.on("prepare", "schedule.yml")                  # a schedule is about no ticket, and reads what its job on GitHub may
        self.assertEqual(ask("WEB-12")[0], 200)

    def test_only_a_schedule_s_step_lists_the_runs_kept_once(self):
        route, ask = "/v1/sessions/runs/read", LEDGERS["/v1/sessions/runs/read"]
        whole = {"schema": 1, "repo": "agents", "since": "2026-12-25T00:00:00Z", "after": 0, "limit": 100, "jobs": True}
        self.assertEqual(self.ask(route, whole)[0], 200, self.lines[-1])
        self.listed({"ledger_read": [".forgejo/workflows/work.yml"]})
        self.on("prepare", "work.yml")
        self.assertEqual(self.ask(route, ask)[0], 200, self.lines[-1])
        sent = len(self.store.calls)
        for body in (whole, {**ask, "jobs": True}, {**ask, "ids": None}):
            self.assertEqual((self.ask(route, body)[0], self.lines[-1]["reason"]), (403, "not_by_number"), body)
        self.assertEqual(len(self.store.calls), sent)

    def test_nothing_is_open_until_the_configuration_lists_it(self):
        self.listed({name: () for name in LISTED})
        for route, body in self.every():
            self.assertEqual((self.ask(route, body)[0], self.ask(route, body)[1]["reason"]), (403, "wrong_workflow"), route)

    def test_no_configuration_lists_one_file_for_a_read_and_for_keeping(self):
        """The file that files handles what the model wrote."""
        def settings(routes):
            return broker.parse_config(json.dumps(configured(dict(FORGE, repositories=[dict(FORGE["repositories"][0], routes=routes)]))))
        settings(LISTED)
        for read in ("schedule_read", "ledger_read"):
            for listed in ({read: [PREPARE, FILING]}, {read: [FILING]}, {"schedule_keep": [FILING, PREPARE]}):
                with self.subTest(read=read, listed=listed), self.assertRaisesRegex(broker.ConfigError, "for a read and for `schedule_keep`"):
                    settings({**{k: v for k, v in LISTED.items() if k in (read, "schedule_keep")}, **listed})

    def test_a_grant_ends_with_its_try_and_another_s_is_none(self):
        for route, body in self.every():
            with self.subTest(route=route):
                self.assertEqual(self.ask(route, body, "x" * 43)[0], 403)
        self.on("prepare", "schedule.yml", on=False)
        for route, body in self.every():
            with self.subTest(route=route):
                self.assertEqual((self.ask(route, body)[0], self.ask(route, body)[1]["reason"]), (403, "no_grant"))

    def test_no_other_route_takes_one(self):
        """The routes that write what a run may not: the tick's, the ledgers' lines, a feed."""
        for route in ("/v1/feed", "/v1/sessions/ledger", "/v1/sessions/runs", "/v1/sessions/ledger/write", "/v1/sessions/ledger/source", "/v1/plane/create",
                      "/v1/chain/start", "/v1/chain/show", "/v1/chain/open"):
            with self.subTest(route=route):
                self.assertIn(self.ask(route)[0], (403, 404))
        self.assertEqual(self.store.calls, [])

    def test_the_list_of_chains_is_for_the_file_that_is_listed_for_it(self):
        """The shift doctor's numbers are read in the job that holds no identity token."""
        ask = {"schema": 1, "hours": 360, "kind": "schedule", "before": None}
        self.assertEqual((self.ask("/v1/chain/show", ask)[0], self.ask("/v1/chain/show", ask)[1].get("reason")), (403, "wrong_workflow"))
        self.listed({"chain_show": [PREPARE]})
        for _ in range(2):                          # a grant is no token that counts once
            status, line = self.ask("/v1/chain/show", ask)[0], self.lines[-1]
            self.assertEqual((status, line.get("by"), line.get("run_id")), (200, "home", "41"), line)
        self.assertEqual({k: self.rows.last("show")[k] for k in ("home", "kind", "hours")}, {"home": REPO, "kind": "schedule", "hours": 360})
        self.assertEqual(self.ask("/v1/chain/show", {**ask, "hours": 361})[0], 400)
        self.assertEqual(self.ask("/v1/chain/show", ask, "x" * 43)[0], 403)
        for route in ("/v1/chain/start", "/v1/chain/kept", "/v1/chain/open"):
            self.assertEqual(self.ask(route, ask)[0], 403, route)
        self.on("file", "schedule-file.yml")
        self.assertEqual(self.ask("/v1/chain/show", ask)[0], 403)
        self.on("prepare", "schedule.yml", on=False)
        self.assertEqual(self.ask("/v1/chain/show", ask)[0], 403, "its try is over")
        self.rows.says["holder"] = lambda ask: None
        self.assertEqual(self.ask("/v1/chain/show", ask)[0], 503)

    def test_of_every_route_there_is_only_the_listed_ones_know_it(self):
        """Read from the broker's own router, so a new route (the tick's switch brought one) is asked too."""
        # The chain's own, which a grant is for, and the ticket's exchange, which looks at the ticket alone.
        listed = {*READS, TICKET, *LEDGERS, "/v1/chain/take", "/v1/chain/ask", "/v1/chain/earlier", "/v1/chain/end", "/v1/schedule/token"}
        open_ = set()
        for route in every_route():
            for method in ("POST", "GET"):
                before = len(self.lines)
                status = self.broker.handle(method, route, {"authorization": f"Bearer {GRANT}"}, "192.0.2.9", json.dumps({"schema": 1}).encode())[0]
                if status not in (401, 403, 404, 405) or any(line.get("business") for line in self.lines[before:]):
                    open_.add(route)
        self.assertEqual(open_ - listed, set())
        self.assertIn(ticks.TURN_ROUTE, every_route())
        self.assertEqual(self.ask(ticks.TURN_ROUTE)[0], 403)

    def test_it_reads_more_than_once_and_leaves_no_trace_in_the_used_tokens(self):
        for observed in (200, 429, 429):        # the lab's numbers have a pause of their own between two reads
            self.assertEqual(self.ask("/v1/sessions/ledger/read", LEDGERS["/v1/sessions/ledger/read"])[0], 200, self.lines[-1])
            self.assertEqual(self.ask("/v1/observe")[0], observed, self.lines[-1])
        self.assertEqual(self.store.calls[-1]["headers"]["Session-Tenant"], "example")
        self.broker.feeds.tokens.seen("anything", self.broker.clock())
        self.assertEqual(len(self.broker.feeds.tokens), 0, "a job that asks without end fills the memory the tick needs")

    def test_a_store_that_does_not_answer_is_asked_again(self):
        self.rows.says["holder"] = lambda ask: None
        for route, body in self.every():
            with self.subTest(route=route):
                self.assertEqual(self.ask(route, body)[0], 503)

    def test_a_repository_that_is_no_home_here_reads_nothing(self):
        tie = {"start": "s", "step": "prepare", "try": 1, "workflow": "schedule.yml", "repository": "example-forge/elsewhere", "name": "n", "about": {}}
        self.rows.says["runs"] = lambda ask: {"runs": {n: tie for n in ask["runs"]}}
        self.assertEqual((self.ask("/v1/observe")[0], self.ask("/v1/observe")[1]["reason"]), (403, "unknown_repository"))

    def test_a_number_github_could_have_given(self):
        self.on("file", "schedule-file.yml", run=str(broker.FORGE_RUNS_BELOW))
        self.assertEqual((self.ask(KEEP)[0], self.ask(KEEP)[1]["reason"]), (403, "bad_run"))

    def test_without_chains_a_grant_is_nothing(self):
        self.broker.run_chain = None
        for route, body in self.every():
            self.assertEqual(self.ask(route, body)[0], 403, route)
        self.assertIsNotNone(runchain.GRANT_RE.fullmatch(GRANT))


if __name__ == "__main__":
    unittest.main()
