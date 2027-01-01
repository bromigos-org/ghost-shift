"""POST /v1/observe: the lab's numbers for the shift doctor
(docs/shift-doctor.md). Only a schedule's observe job, by its identity
token; the caller chooses no query."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import CONFIG, NOW, REPO, SCHEDULE, TICK, Case, claims, sign  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def observe_claims(**changes) -> dict:
    base = {"sub": f"repo:{REPO}:environment:agents", "workflow": "Schedule", "event_name": "workflow_dispatch", "workflow_ref": SCHEDULE,
            "job_workflow_ref": SCHEDULE, "environment": "agents", "run_id": "888001"}
    base.update(changes)
    return claims(**base)


QUERIES = {"node_cpu_busy_avg_24h": "max by (nodename) (1 - rate(node_cpu_seconds_total{mode=\"idle\"}[24h]))",
           "argocd_apps": "max by (name, sync_status, health_status) (argocd_app_info)"}


def vector(*series):
    return json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": metric, "value": [NOW, str(value)]} for metric, value in series]}}).encode()


class FakePrometheus:
    def __init__(self):
        self.calls = []
        self.answers = {}
        self.fail = set()

    def __call__(self, url, timeout):
        self.calls.append((url, timeout))
        for name, query in QUERIES.items():
            if url.endswith(broker.urllib.parse.quote(query, safe="")):
                if name in self.fail:
                    raise OSError("timed out")
                return self.answers.get(name, vector())
        raise AssertionError(f"unexpected query {url}")


class Observe(Case):
    def setUp(self):
        super().setUp()
        self.prom = FakePrometheus()
        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"],
                                                         "queries": QUERIES}), {"example"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=self.prom, clock=lambda: self.mono)

    def ask(self, token=None, body=b'{"schema": 1}'):
        headers = {"authorization": f"Bearer {token if token is not None else sign(observe_claims())}"} if token != "" else {}
        return self.broker.handle("POST", "/v1/observe", headers, "192.0.2.50", body)

    def last_line(self) -> dict:
        return [line for line in self.lines if line.get("event") == "observe"][-1]

    def test_the_observe_job_gets_every_configured_query(self):
        self.prom.answers["node_cpu_busy_avg_24h"] = vector(({"__name__": "x", "nodename": "ci-node", "instance": "node-a:9100"}, 0.11))
        self.prom.answers["argocd_apps"] = vector(({"name": "board", "sync_status": "Synced", "health_status": "Healthy"}, 1))
        status, answer = self.ask()
        self.assertEqual(status, 200)
        self.assertEqual(answer["schema"], 1)
        self.assertEqual(answer["results"]["node_cpu_busy_avg_24h"],
                         {"status": "ok", "series": [{"labels": {"instance": "node-a:9100", "nodename": "ci-node"}, "value": 0.11}]})
        self.assertEqual(answer["results"]["argocd_apps"]["series"][0]["labels"]["health_status"], "Healthy")
        self.assertEqual(len(self.prom.calls), 2)
        self.assertTrue(all(url.startswith("http://prometheus.monitoring:9090/api/v1/query?query=") for url, _ in self.prom.calls))
        line = self.last_line()
        self.assertEqual((line["decision"], line["business"], line["queries"], line["answered"]), ("answered", "example", 2, 2))
        # Its runs whose engine went quiet (docs/shift-doctor.md, "Silent waits"): none here.
        self.assertEqual(answer["quiet_runs"], {"schema": 1, "limit_minutes": 15, "items": []})
        # How near the store's answers came to the relay's limit (control#2870): the doctor's `store_answer_size`.
        self.assertEqual((answer["store_answers"]["schema"], answer["store_answers"]["limit_bytes"]), (1, broker.MAX_SESSIONS_ANSWER_BYTES))
        self.assertIsInstance(answer["store_answers"]["items"], list)

    def test_what_the_store_set_aside_is_said_to_the_doctor(self):
        """docs/shift-doctor.md, `events_aside`: the store's own count, its known fields alone; nothing when it has no answer."""
        from test_broker import FakeStore
        self.assertNotIn("events_aside", self.ask()[1], "no store here")
        token_file = os.path.join(self.dir.name, "writer_broker")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" + "0123456789abcdef" * 4)
        item = {"type": "state.changed", "adapter": "feed", "why": "too_slow", "count": 2, "tries": 3, "since": "2026-12-24T19:01:00Z"}
        answered = {"schema": 1, "waiting": 2, "refused": 0, "persons": 1, "since": "2026-12-24T19:01:00Z", "items": [dict(item, words="private")]}
        for store_side, expected in ((FakeStore(answer=json.dumps(answered).encode()), dict(answered, items=[item])),
                                     (FakeStore(answer=json.dumps(dict(answered, search_index_missing_since="2026-12-27T08:00:00Z")).encode()),
                                      dict(answered, items=[item], search_index_missing_since="2026-12-27T08:00:00Z")),
                                     (FakeStore(status=404, answer=b"{}"), None), (FakeStore(answer=b'{"schema": 1, "waiting": "2", "items": []}'), None),
                                     (FakeStore(fail="timeout"), None)):
            self.broker.sessions = broker.SessionsRelay("http://store:8091/v1/append", token_file, store_side)
            self.now += 120
            status, answer = self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))
            self.assertEqual((status, answer.get("events_aside")), (200, expected))
            call = next(c for c in store_side.calls if c["url"].endswith("/v1/aside"))
            self.assertEqual((call["method"], call["body"], call["headers"]["Session-Tenant"]), ("GET", None, "example"))

    def test_a_desk_with_no_seat_is_said_to_the_doctor(self):
        """VECTOR's calls (meetjoins.observed; docs/shift-doctor.md `desk_calls`): a company with a desk and no `meet.seat`
        joins no call it is invited to (2026-12-11, NORTHWIND). Without a desk or Google, nothing is said."""
        status, answer = self.ask()
        self.assertEqual(status, 200)
        self.assertNotIn("desk_calls", answer)
        import dataclasses
        settings = self.broker.settings
        businesses = tuple(dataclasses.replace(b, workflows={**b.workflows, ".github/workflows/desk.yml": ("desk",)}) if b.name == "example" else b
                           for b in settings.businesses)
        self.broker.settings = dataclasses.replace(settings, businesses=businesses)
        self.now += 120
        status, answer = self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))
        self.assertEqual(status, 200)
        self.assertEqual(answer["desk_calls"], {"schema": 1, "desk": True, "seat": False, "joins": "off", "grace_minutes": 10, "items": []})

    def test_the_body_chooses_nothing(self):
        for body in (b"", b'{"schema": 1, "query": "up"}', b'{"queries": ["up"]}', b"not json"):
            self.now += 120
            self.assertEqual(self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)), body=body)[0], 400, body)
        self.assertEqual(self.prom.calls, [])

    def test_a_business_scoped_broker_asks_its_own_query_and_nothing_a_request_names(self):
        """A broker whose configuration keeps one query of its business's own
        namespace (the lab's helm/agent-broker `observe.keep`; NORTHWIND's
        instance). Its network rule reaches all of Prometheus, so
        the configuration is the only thing that narrows what is asked: a
        request that names a query (one the lab's chart has but this
        configuration left out) or carries raw PromQL, in any field, is
        refused before Prometheus is asked, and a good request runs exactly
        the configured query, never another."""
        own = 'max by (namespace, pool, pod, reason) (max_over_time(kube_pod_status_disruption_reason{namespace="business-example"}[24h])) == 1'
        asked = []

        def get(url, timeout):
            asked.append(broker.urllib.parse.unquote(url.split("?query=", 1)[1]))
            return vector(({"namespace": "business-example", "pool": "example-agents", "pod": "example-agents-a1b2c-runner-d3e4f",
                            "reason": "TerminationByKubelet"}, 1))

        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"],
                                                         "queries": {"lane_pods_stopped_24h": own}}), {"example"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=get, clock=lambda: self.mono)
        other = 'max by (name, sync_status, health_status) (argocd_app_info)'
        bodies = [
            # a query name the lab's chart has, left out of this configuration
            {"schema": 1, "queries": ["argocd_apps"]}, {"schema": 1, "query": "argocd_apps"}, {"schema": 1, "keep": ["argocd_apps"]},
            {"schema": 1, "names": ["node_cpu_busy_avg_24h", "lane_pods_stopped_24h"]},
            # raw PromQL, by any key, and a query of another namespace in place of its own
            {"schema": 1, "query": other}, {"schema": 1, "promql": "up"}, {"schema": 1, "queries": {"lane_pods_stopped_24h": other}},
            {"schema": 1, "queries": {"lane_pods_stopped_24h": own.replace("business-example", "business-other")}},
            {"schema": 2}, ["lane_pods_stopped_24h"], "up",
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.now += 120
                token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
                self.assertEqual(self.ask(token, body=json.dumps(body).encode()),
                                 (400, {"error": "bad_request", "reason": "the body is {\"schema\": 1}"}))
                self.assertEqual((self.last_line()["decision"], self.last_line()["reason"]), ("refused", "not_a_request"))
        self.assertEqual(asked, [], "nothing a request named reached Prometheus")
        self.now += 120
        status, answer = self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))
        self.assertEqual(status, 200)
        self.assertEqual(asked, [own], "exactly the configured query, once")
        self.assertEqual(list(answer["results"]), ["lane_pods_stopped_24h"])
        self.assertEqual(answer["results"]["lane_pods_stopped_24h"]["series"][0]["labels"]["reason"], "TerminationByKubelet")

    def test_other_jobs_are_refused(self):
        cases = {
            "wrong_workflow": observe_claims(workflow_ref=TICK, job_workflow_ref=TICK),
            "bad_environment": observe_claims(environment="agent-account-1"),
            "wrong_event": observe_claims(event_name="push"),
            "wrong_runner": observe_claims(runner_environment="github-hosted"),
            "wrong_ref": observe_claims(ref="refs/heads/feature"),
        }
        for reason, token_claims in cases.items():
            self.assertEqual(self.ask(sign(token_claims)), (403, {"error": "forbidden"}), reason)
            self.assertEqual(self.last_line()["reason"], reason)
        # A ticket job's token (an account's environment) is not the observe job's.
        self.assertEqual(self.ask(sign(claims(workflow_ref=SCHEDULE, job_workflow_ref=SCHEDULE)))[0], 403)
        self.assertEqual(self.ask(""), (403, {"error": "forbidden"}))
        self.assertEqual(self.prom.calls, [])

    def test_an_observe_token_gets_no_ticket(self):
        status, _ = self.broker.handle("POST", "/v1/ticket", {"authorization": f"Bearer {sign(observe_claims())}"}, "192.0.2.9",
                                       json.dumps({"purpose": "schedule"}).encode())
        self.assertEqual(status, 403)

    def test_a_token_works_once_and_a_business_asks_once_a_minute(self):
        token = sign(observe_claims())
        self.assertEqual(self.ask(token)[0], 200)
        self.assertEqual(self.ask(token), (403, {"error": "forbidden"}))
        self.assertEqual(self.last_line()["reason"], "replayed_token")
        self.now += 10
        fresh = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.ask(fresh)[0], 429)
        self.now += broker.OBSERVE_MIN_INTERVAL_SECONDS
        self.assertEqual(self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 200)

    def test_a_failed_query_is_an_error_entry_not_a_failure(self):
        self.prom.fail.add("argocd_apps")
        status, answer = self.ask()
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"]["argocd_apps"], {"status": "error", "reason": "OSError"})
        self.assertEqual(answer["results"]["node_cpu_busy_avg_24h"]["status"], "ok")

    def test_answers_are_capped(self):
        many = [({"name": f"app-{i}", **{f"l{j}": "v" * 500 for j in range(12)}}, i) for i in range(broker.MAX_OBSERVE_SERIES + 50)]
        self.prom.answers["argocd_apps"] = vector(*many)
        series = self.ask()[1]["results"]["argocd_apps"]["series"]
        self.assertEqual(len(series), broker.MAX_OBSERVE_SERIES)
        self.assertLessEqual(len(series[0]["labels"]), broker.MAX_OBSERVE_LABELS)
        self.assertTrue(all(len(v) <= broker.MAX_OBSERVE_LABEL_CHARS for v in series[0]["labels"].values()))
        self.assertIsNone(broker.shape_series(b'{"status": "success", "data": {"resultType": "matrix", "result": []}}'))
        self.assertEqual(broker.shape_series(vector(({}, "NaN"), ({}, "1.5"))), [{"labels": {}, "value": 1.5}])

    def test_a_business_not_configured_is_refused(self):
        self.broker.observe_desk = broker.ObserveDesk(broker.ObserveConfig("http://p:9090", ("other",), QUERIES), get=self.prom)
        self.assertEqual(self.ask()[0], 403)
        self.assertEqual(self.last_line()["reason"], "business_not_configured")

    def test_without_a_configuration_there_is_no_route(self):
        self.broker.observe_desk = broker.ObserveDesk()
        self.assertEqual(self.ask(), (404, {"error": "not found"}))

    def test_the_configuration_is_strict(self):
        good = {"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"], "queries": QUERIES}
        for change in ({"extra": 1}, {"prometheus": "http://prometheus/path"}, {"businesses": ["nobody"]}, {"businesses": []},
                       {"queries": {}}, {"queries": {"Bad-Name": "up"}}, {"queries": {"ok": "x" * (broker.MAX_OBSERVE_QUERY_CHARS + 1)}}):
            with self.assertRaises(broker.ConfigError, msg=change):
                broker.parse_observe_config(json.dumps({**good, **change}), {"example"})

    def test_past_the_limit_a_query_is_left_out_and_the_broker_runs(self):
        """Until 2026-12-16 the 49th query stopped the broker from starting: three pull requests, each green by itself,
        would have made 49 in the lab. A measurement may never take the tools away."""
        good = {"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"]}
        most = broker.MAX_OBSERVE_QUERIES
        self.assertEqual(most, 96)
        config = broker.parse_observe_config(json.dumps({**good, "queries": {f"q{n}": "up" for n in range(most)}}), {"example"})
        self.assertEqual((len(config.queries), config.dropped), (most, ()))
        config = broker.parse_observe_config(json.dumps({**good, "queries": {f"q{n}": "up" for n in range(most + 2)}}), {"example"})
        self.assertEqual((len(config.queries), config.dropped), (most, (f"q{most}", f"q{most + 1}")))
        asked = []
        answer = json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}).encode()
        results = broker.ObserveDesk(config, get=lambda url, timeout: asked.append(url) or answer).run()
        self.assertEqual((len(asked), len(results)), (most, most + 2))
        self.assertEqual(results[f"q{most}"], {"status": "error", "reason": "over_the_limit"}, "said in the answer, never just missing")
        self.assertEqual(results["q0"]["status"], "ok")
        # Only the number is loosened: past the limit too, a query it cannot take is an error.
        with self.assertRaises(broker.ConfigError):
            broker.parse_observe_config(json.dumps({**good, "queries": {**{f"q{n}": "up" for n in range(most)}, "Bad-Name": "up"}}), {"example"})

    def test_the_example_file_parses_and_names_what_the_doctor_reads(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "observe.example.json")
        with open(path, encoding="utf-8") as handle:
            config = broker.parse_observe_config(handle.read(), {"example"})
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        from agentlib import doctor
        self.assertEqual(sorted(config.queries), sorted(doctor.LAB_QUERIES))

    def test_build_reads_the_file_and_without_it_there_is_none(self):
        path = os.path.join(self.dir.name, "observe.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"], "queries": QUERIES}, handle)
        config_path = os.path.join(self.dir.name, "config.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump(CONFIG, handle)
        built = broker.build(config_path, self.dir.name, fetch=lambda: b"{}", observe_config=path)
        self.assertEqual(built.observe_desk.config.businesses, ("example",))
        self.assertIsNone(broker.build(config_path, self.dir.name, fetch=lambda: b"{}", observe_config=path + ".missing").observe_desk.config)


if __name__ == "__main__":
    unittest.main()


class OutsideUsers(Case):
    """The goal keeper's count of outside users (`/v1/usage/outside`): by the
    observe job's identity, only for a business that turned the cloud read on,
    numbers only."""

    def setUp(self):
        super().setUp()
        import gcp
        import test_gcp

        token_file = os.path.join(self.dir.name, "gcp-token")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write(test_gcp.projected())
        self.google = test_gcp.FakeGoogle()
        self.google.answers["https://monitoring.googleapis.com/"] = {"timeSeries": [{"metric": {"type": gcp.OUTSIDE_USERS_METRIC},
                                                                                        "points": [{"interval": {"endTime": "2026-12-19T08:00:00Z"},
                                                                                                    "value": {"int64Value": "12"}}]}]}

        def desk(reads):
            sites = gcp.parse_config(json.dumps({"businesses": {"example": test_gcp.entry(token_file=token_file, reads=reads)}}), {"example"})
            return gcp.GcpDesk(sites, state_dir="", send=self.google, clock=lambda: self.now)
        self.desk_for = desk
        self.broker.gcp = desk(["outside_users"])

    def read(self, token=None, body=b'{"schema": 1}'):
        headers = {"authorization": f"Bearer {token if token is not None else sign(observe_claims())}"}
        return self.broker.handle("POST", "/v1/usage/outside", headers, "192.0.2.50", body)

    def test_the_observe_job_reads_the_days_counts(self):
        status, answer = self.read()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["outside_users"]["points"], [{"day_end": "2026-12-19T08:00:00Z", "count": 12}])
        self.assertEqual([line["decision"] for line in self.lines if line.get("event") == "outside_users"], ["answered"])

    def test_refused_without_the_read_a_good_identity_or_a_good_body(self):
        for body in (b'{"schema": 1, "days": 60}', b'{"schema": true}', b'{"schema": 1.0}', b'[]'):
            self.assertEqual(self.read(body=body)[0], 400, body)
        self.assertEqual(self.read(token=sign(observe_claims(environment="other")))[0], 403)
        token = sign(observe_claims())
        self.assertEqual(self.read(token=token)[0], 200)
        self.assertEqual(self.read(token=token)[0], 403, "an identity token is taken once")
        self.broker.gcp = self.desk_for(["error_groups"])
        self.assertEqual(self.read()[0], 404, "a business that did not turn the read on")


class PayingCustomers(Case):
    """The goal keeper's count of paying customers (`/v1/usage/paying`): the
    same rules as outside users, from its own read and metric; a failure is
    an error, never a count of 0."""

    def setUp(self):
        super().setUp()
        import gcp
        import test_gcp

        token_file = os.path.join(self.dir.name, "gcp-token")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write(test_gcp.projected())
        self.google = test_gcp.FakeGoogle()
        self.google.answers["https://monitoring.googleapis.com/"] = {"timeSeries": [{"metric": {"type": gcp.PAYING_CUSTOMERS_METRIC},
                                                                                        "points": [{"interval": {"endTime": "2026-12-19T08:00:00Z"},
                                                                                                    "value": {"int64Value": "1"}}]}]}

        def desk(reads):
            sites = gcp.parse_config(json.dumps({"businesses": {"example": test_gcp.entry(token_file=token_file, reads=reads)}}), {"example"})
            return gcp.GcpDesk(sites, state_dir="", send=self.google, clock=lambda: self.now)
        self.desk_for = desk
        self.broker.gcp = desk(["paying_customers"])

    def read(self, token=None, body=b'{"schema": 1}'):
        headers = {"authorization": f"Bearer {token if token is not None else sign(observe_claims())}"}
        return self.broker.handle("POST", "/v1/usage/paying", headers, "192.0.2.50", body)

    def test_the_observe_job_reads_the_days_counts(self):
        status, answer = self.read()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["paying_customers"]["points"], [{"day_end": "2026-12-19T08:00:00Z", "count": 1}])
        self.assertNotIn("outside_users", answer)
        self.assertEqual([line["decision"] for line in self.lines if line.get("event") == "paying_customers"], ["answered"])

    def test_refused_without_its_own_read_a_good_identity_or_a_good_body(self):
        for body in (b'{"schema": 1, "days": 60}', b'{"schema": true}', b'[]'):
            self.assertEqual(self.read(body=body)[0], 400, body)
        self.assertEqual(self.read(token=sign(observe_claims(environment="other")))[0], 403)
        self.assertEqual(self.broker.handle("GET", "/v1/usage/paying", {}, "192.0.2.50", b"")[0], 405)
        self.broker.gcp = self.desk_for(["outside_users"])
        self.assertEqual(self.read()[0], 404, "the outside-users read does not open this one")

    def test_a_failing_read_is_unavailable_not_zero(self):
        self.google.status["https://monitoring.googleapis.com/"] = 500
        status, answer = self.read()
        self.assertEqual(status, 503)
        self.assertNotIn("paying_customers", answer)
        self.assertEqual([line["decision"] for line in self.lines if line.get("event") == "paying_customers"], ["unavailable"])
