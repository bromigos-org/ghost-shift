"""A scheduled run on the lab's own forge at the broker (docs/security.md,
"A run on the forge"): the file that prepares may read what schedule.yml's
observe job may on GitHub, the one that files may not, and both get the
ticket for their GitHub tokens. On GitHub nothing changes: test_observe.py,
test_schedule_token.py and the other routes' own tests hold that."""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import schedtoken  # noqa: E402
from test_broker import NOW, FakeStore, sign, tick_claims  # noqa: E402
from test_forge_identity import FORGE, REPO, ForgeCase, configured, run, setUpModule  # noqa: E402,F401
from test_observe import observe_claims  # noqa: E402

PREPARE, FILING, OTHER = (f".forgejo/workflows/{name}.yml" for name in ("schedule", "schedule-file", "work"))
ROUTES = {"schedule_read": [PREPARE], "schedule_ticket": [PREPARE, FILING], "schedule_keep": [FILING], "ledger_write": [OTHER]}
READS = ("/v1/observe", "/v1/plane/snapshot", "/v1/linear/snapshot", "/v1/plane/meeting", "/v1/linear/meeting", "/v1/google/read", "/v1/traces/costs", "/v1/traces/scores",
         "/v1/admin/read", "/v1/admin/spend", "/v1/usage/outside", "/v1/usage/paying", "/v1/capabilities", "/v1/schedule/feedback")
TICKET, KEEP = "/v1/schedule/ticket", "/v1/schedule/digest"


def of(path, **changes) -> dict:
    return run(workflow_ref=f"{REPO}/{path}@refs/heads/main", **changes)


class Scheduled(ForgeCase):
    def setUp(self):
        super().setUp()
        self.broker.settings = broker.parse_config(json.dumps(configured(dict(FORGE, repositories=[dict(FORGE["repositories"][0], routes=ROUTES)]))))
        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"],
                                                         "queries": {"up": "up"}}), {"example"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=lambda url, timeout: b'{"status": "success", "data": {"resultType": "vector", "result": []}}',
                                                      clock=lambda: self.mono)
        self.issued = []

    def ask(self, route, claims, **more):
        before = len(self.lines)
        status = self.broker.handle("POST", route, {"authorization": f"Bearer {self.token(claims, **more)}"}, "192.0.2.9", b'{"schema": 1}')[0]
        said = [entry for entry in self.lines[before:] if entry.get("decision") in ("refused", "unavailable")]
        return status, said[-1]["reason"] if said else ""

    def test_each_file_may_ask_what_it_is_listed_for_and_nothing_else(self):
        """Let in: the broker's line names the business the token proved, whatever it then says to a body this bare."""
        may = {PREPARE: {*READS, TICKET}, FILING: {TICKET, KEEP}, OTHER: set()}
        for n, (path, routes) in enumerate(may.items()):
            for m, route in enumerate((*READS, TICKET, KEEP)):
                before = len(self.lines)
                status, why = self.ask(route, of(path, run_id=str(100 * (n + 1) + m)))
                line = self.lines[before:][-1]
                with self.subTest(path=path, route=route, line=line):
                    if route in routes:
                        self.assertEqual(line.get("business"), "example")
                        self.assertNotIn(status, (403, 503))
                    else:
                        self.assertEqual((status, why), (403, "wrong_workflow"))
                        self.assertNotIn("business", line)

    def test_an_owners_digest_reaches_the_store_with_its_run_s_number(self):
        token_file = os.path.join(self.dir.name, "digest_writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" + "0123456789abcdef" * 4 + "\n")
        store = FakeStore(answer=b'{"schema": 1, "status": "written"}')
        self.broker.sessions = broker.SessionsRelay("http://session-store.session-store:8091/v1/append", token_file, store)
        body = json.dumps({"schema": 1, "schedule": "cost-guard", "title": "Cost guard", "body": "the text"}).encode()

        def keep(claims):
            return self.broker.handle("POST", KEEP, {"authorization": f"Bearer {self.token(claims)}"}, "192.0.2.9", body)
        self.assertEqual(keep(of(FILING, run_id="77")), (200, {"schema": 1, "status": "written"}))
        sent = json.loads(store.calls[-1]["body"])
        self.assertEqual((store.calls[-1]["headers"]["Session-Tenant"], sent["run_id"], sent["run_attempt"], sent["body"]), ("example", 77, 1, "the text"))
        # A number GitHub could have given is no forge's: the store could not tell the two digests apart.
        self.assertEqual(keep(of(FILING, run_id=str(broker.FORGE_RUNS_BELOW - 1)))[0], 200)
        self.assertEqual(keep(of(FILING, run_id=str(broker.FORGE_RUNS_BELOW)))[0], 403)
        self.assertEqual((self.lines[-1]["reason"], len(store.calls)), ("bad_run", 2))

    def test_what_was_spent_is_read_once_verified(self):
        """On GitHub the tick may read it too: one look at the token for either."""
        seen, verify = [], broker.verify_token
        with mock.patch.object(broker, "verify_token", side_effect=lambda *a: seen.append(1) or verify(*a)):
            for claims, status in ((observe_claims(), 404), (tick_claims(), 404), (observe_claims(workflow_ref="x", job_workflow_ref="x"), 403)):
                seen.clear()
                got = self.broker.handle("POST", "/v1/admin/spend", {"authorization": f"Bearer {sign(claims)}"}, "192.0.2.9", b'{"schema": 1}')[0]
                self.assertEqual((got, len(seen)), (status, 1), self.lines[-1])

    def test_what_was_spent_is_a_scheduled_run_s_and_the_tick_s_of_the_side_that_counts(self):
        """Beside the tick's switch (ticks.py): a scheduled run on either side reads it whatever the switch, the tick only on its own."""
        tick, spend = ".forgejo/workflows/tick.yml", "/v1/admin/spend"
        config = configured(dict(FORGE, repositories=[dict(FORGE["repositories"][0], routes=dict(ROUTES, tick=[tick], sessions=[".forgejo/workflows/sessions-tick.yml"]))]))

        def github(claims):
            return self.broker.handle("POST", spend, {"authorization": f"Bearer {sign(claims)}"}, "192.0.2.9", b'{"schema": 1}')
        for n, side in enumerate(("github", "forge")):
            config["businesses"]["example"]["tick"] = side
            with mock.patch.object(broker, "LEDGER_PLACE_FIELD", "place"):      # the store that can tell the two sides' runs apart
                self.broker.settings = broker.parse_config(json.dumps(config))
            with self.subTest(side=side):
                self.assertEqual(self.ask(spend, of(PREPARE, run_id=f"50{n}"))[0], 404, self.lines[-1])          # let in; this lab has no acts
                self.assertEqual(self.ask(spend, of(FILING, run_id=f"51{n}")), (403, "wrong_workflow"))
                self.assertEqual(self.ask(spend, of(PREPARE, run_id=f"52{n}", actor="a-person")), (403, "wrong_actor"))
                self.assertEqual(github(observe_claims())[0], 404, self.lines[-1])
                self.assertEqual(self.ask(spend, of(tick, run_id=f"53{n}")), (404, "no_acts") if side == "forge" else (403, "forges_tick_is_off"))
                status, answer = github(tick_claims())
                self.assertEqual((status, answer.get("reason")), (404, None) if side == "github" else (403, "githubs_tick_is_off"), self.lines[-1])

    def test_nobody_elses_run_of_main_s_file(self):
        for changes, reason in (({"actor": "forgejo-actions"}, "started_by_a_job"), ({"actor": "a-person"}, "wrong_actor"), ({"event_name": "push"}, "wrong_event"),
                                ({"event_name": "schedule", "actor": "forgejo-actions", "ref": "main", "ref_type": ""}, "wrong_event"),
                                ({"ref": "refs/heads/evil", "sub": f"repo:{REPO}:ref:refs/heads/evil"}, "wrong_ref"),
                                ({"repository": "example-forge/other"}, "unknown_repository")):
            for route in (READS[0], TICKET, KEEP):
                path = FILING if route == KEEP else PREPARE
                with self.subTest(route=route, changes=changes):
                    self.assertEqual(self.ask(route, of(path, **changes)), (403, reason))

    def test_a_token_counts_once_across_the_routes(self):
        first = of(PREPARE)
        self.assertEqual(self.ask("/v1/observe", first)[0], 200, self.lines[-1])
        for route in ("/v1/observe", "/v1/plane/snapshot", TICKET):
            self.assertEqual(self.ask(route, first), (403, "replayed_token"), route)

    def test_the_forge_s_key_alone_signs_it_and_github_s_still_works(self):
        self.assertEqual(self.broker.handle("POST", "/v1/observe", {"authorization": f"Bearer {sign(of(PREPARE))}"}, "192.0.2.9", b'{"schema": 1}')[0], 403)
        self.assertEqual(self.broker.handle("POST", "/v1/observe", {"authorization": f"Bearer {sign(observe_claims())}"}, "192.0.2.9", b'{"schema": 1}')[0], 200)
        self.assertEqual(self.broker.handle("POST", "/v1/observe", {"authorization": f"Bearer {self.token(observe_claims())}"}, "192.0.2.9", b'{"schema": 1}')[0], 403,
                         "GitHub's claims with the forge's key")

    def test_a_token_from_before_this_broker_s_start_is_asked_for_again(self):
        self.broker.started = NOW
        for route in (*READS, TICKET):
            self.assertEqual(self.ask(route, of(PREPARE)), (503, "before_start"), route)
        self.assertEqual(self.ask(KEEP, of(FILING)), (503, "before_start"))

    def test_its_ticket_is_the_run_s(self):
        class Desk(schedtoken.ScheduleDesk):
            def held(self, business):
                return True

            def issue(desk, business, owner, run_id, now):
                self.issued.append((business, owner, run_id))
                return {"ticket": "t" * 43, "expires_at": now + 60, "uses": 6}
        self.broker.schedule = Desk(self.dir.name)
        self.assertEqual(self.ask(TICKET, of(FILING, run_id="77"))[0], 200)
        self.assertEqual(self.issued, [("example", "example-org", "77")], "tokens for GitHub's repositories, by the business's own name there")

    def test_without_the_route_in_the_configuration_nothing_is_open(self):
        self.broker.settings = broker.parse_config(json.dumps(configured()))
        for route in (READS[0], TICKET, KEEP):
            self.assertEqual(self.ask(route, of(PREPARE)), (403, "wrong_workflow"))


if __name__ == "__main__":
    unittest.main()
