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

    def test_the_body_chooses_nothing(self):
        for body in (b"", b'{"schema": 1, "query": "up"}', b'{"queries": ["up"]}', b"not json"):
            self.now += 120
            self.assertEqual(self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)), body=body)[0], 400, body)
        self.assertEqual(self.prom.calls, [])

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
