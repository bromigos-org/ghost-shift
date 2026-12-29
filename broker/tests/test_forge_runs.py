"""A model's run on the lab's own forge gets its credentials by its own pod
(forgeruns.py; docs/security.md, "A model's run on the forge").

What these tests hold:

  * the run's first job registers it and is given no ticket; the model's pod
    claims it once and gets what a GitHub run's ticket opens (`Claims`);
  * only the job it was registered for can: not another run's, which a model
    can start, nor another job of the same run (`Jobs`);
  * a run started by a job's own token, a second attempt, another file's
    purpose or no account registers nothing, and a GitHub job can't name an
    account (`Registers`);
  * a pod that claimed has nothing left, for any run; a run that was claimed
    is nobody else's; both are said by /v1/observe; a restart forgets neither;
  * a pod of another namespace, account or audience, or an API server that
    does not answer, gets nothing and spends nothing (`Pods`);
  * without the configuration nothing changes (`Off`).

Run: python3 -m unittest discover -s broker/tests -v
"""

import base64
import copy
import http.client
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgeruns  # noqa: E402
import test_broker  # noqa: E402
from test_broker import KEYS, Case, Source, claims, jwks, sign  # noqa: E402
from test_forge_identity import FILE, FORGE, configured  # noqa: E402
from test_forge_identity import run as other_run  # noqa: E402

OWN = "eyJhbGciOiJSUzI1NiJ9.broker-own.sig"
AUDIENCE = "agent-broker-run"
ROOM = "example-forge/runs"


def run(**changes) -> dict:
    """The engine's run in the room where models run."""
    return other_run(**{**dict(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/{FILE}@refs/heads/main"), **changes})


def job_token(run_id: int, task: int, signed="good") -> str:
    """What the forge gives each job (services/actions/auth.go `CreateAuthorizationToken`)."""
    claims = {"exp": 1, "nbf": 0, "scp": f"Actions.Results:{run_id}:{task}", "TaskID": task, "RunID": run_id, "JobID": task, "ac": "[]"}
    return ".".join((base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("="), base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("="), signed))


class TheForge:
    """Its two answers, as 15.0.13 gave them (22 December 2026)."""

    def __init__(self):
        self.tasks, self.down = [], False     # (id, job name), the newest first; every one running

    def job(self, run_id=41, name="agent", signed="good") -> str:
        self.tasks.insert(0, (len(self.tasks) + 1, name))
        return job_token(run_id, len(self.tasks), signed)

    def __call__(self, url, token, timeout):
        base = "http://forgejo-http.forgejo-example.svc.cluster.local:3000"
        if self.down:
            raise OSError("connection refused")
        task = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))["TaskID"]
        if not token.endswith(".good") or task not in [t[0] for t in self.tasks]:
            return 500, b"Error runner api getting task: task is not running\n"
        if url == f"{base}/api/actions_pipeline/_apis/pipelines/workflows/0/artifacts":
            return 400, b"run-id does not match\n"
        head = f"{base}/api/v1/repos/{ROOM}/actions/tasks?limit=50&page="
        assert url.startswith(head), url
        page = int(url[len(head):])
        return 200, json.dumps({"workflow_runs": [{"id": n, "name": name, "status": "running"} for n, name in self.tasks[50 * (page - 1):50 * page]]}).encode()


def setUpModule():
    if "github" not in KEYS:
        test_broker.setUpModule()


def pod_token(name: str) -> str:
    return f"eyJhbGciOiJSUzI1NiJ9.{name}.sig"


class ApiServer:
    """TokenReview, for the pods it knows."""

    def __init__(self):
        self.pods, self.down = {}, False

    def add(self, name: str, number: int, namespace="business-example", account="forge-run", audience=AUDIENCE, bound=True) -> str:
        extra = {"authentication.kubernetes.io/pod-name": [name], "authentication.kubernetes.io/pod-uid": [f"00000000-0000-4000-8000-{number:012x}"]}
        self.pods[pod_token(name)] = (audience, {"username": f"system:serviceaccount:{namespace}:{account}", "extra": extra if bound else {}})
        return pod_token(name)

    def __call__(self, url, headers, body, timeout):
        assert headers["Authorization"] == f"Bearer {OWN}"
        if self.down:
            raise OSError("connection refused")
        spec = json.loads(body)["spec"]
        audience, user = self.pods.get(spec["token"], (None, None))
        if audience not in spec["audiences"]:
            return 201, json.dumps({"status": {"authenticated": False}}).encode()
        return 201, json.dumps({"status": {"authenticated": True, "audiences": [audience], "user": user}}).encode()


class RunCase(Case):
    def setUp(self):
        super().setUp()
        if "forge" not in KEYS:
            KEYS["forge"] = test_broker.rsa.generate_private_key(public_exponent=65537, key_size=2048)
        forge = copy.deepcopy(FORGE)
        forge["model_repositories"] = [ROOM]
        forge["repositories"].append({"repository": ROOM, "branch": "main", "routes": {"ticket": [FILE]}})
        self.broker.settings = self.settings = broker.parse_config(json.dumps(configured(forge)))
        self.broker.forge_keys = {"example": broker.Jwks(Source(jwks(("forge-1", KEYS["forge"]))), 3600, 21600, 30, clock=lambda: self.mono,
                                                         log=lambda **f: self.lines.append(f))}
        own = os.path.join(self.dir.name, "sa-token")
        with open(own, "w", encoding="ascii") as handle:
            handle.write(OWN)
        self.api, self.forge = ApiServer(), TheForge()
        found = forgeruns.parse_forge_runs_config(json.dumps({"businesses": {"example": {"namespace": "business-example"}}}), {"example"})
        self.broker.forge_runs = forgeruns.RunPods(forgeruns.RunPodsConfig(found.sites, found.api_server, own, ""), send=self.api, ask_forge=self.forge)

    def register(self, account=1, purpose="author", job="agent", **changes):
        body = {"purpose": purpose, **({} if account is None else {"account": account}), **({} if job is None else {"job": job})}
        return self.ask(sign(run(**changes), key="forge", kid="forge-1"), body=json.dumps(body).encode())

    def claim(self, token, run_id="41", run_attempt="1", purpose="author", job=None, **more):
        job = job or self.forge.job(int(run_id))
        body = json.dumps({"run_id": run_id, "run_attempt": run_attempt, "purpose": purpose, "job_token": job, **more}).encode()
        return self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {token}"}, "192.0.2.10", body)

    def seconds(self) -> list:
        return [(a["why"], a["run"], a["pod"]) for a in self.broker.forge_runs.observed("example", self.now)["seconds"]]


class Claims(RunCase):
    def test_a_registered_run_is_claimed_by_its_pod_and_nobody_holds_a_ticket(self):
        status, answer = self.register()
        self.assertEqual((status, sorted(answer), answer["registered"]), (200, ["expires_at", "registered"], True), self.last())
        status, answer = self.claim(self.api.add("model-1", 1))
        self.assertEqual((status, answer["token"]), (200, test_broker.ACCOUNT_ONE), self.last())
        self.assertEqual((self.last()["decision"], self.last()["run_id"], self.last()["account"]), ("redeemed", "41", 1))

    def test_a_run_on_the_forge_is_offered_the_lab_as_a_run_of_its_room(self):
        # Both the offer and the grant know where the run is: labreads.py asks the forge about it, and never GitHub.
        with (mock.patch.object(self.broker.ghost_sessions, "grant_for", return_value={"grant": "g"}) as given,
              mock.patch.object(self.broker.lab_reads, "offered", return_value=("pods",)) as offered):
            self.register()
            status, answer = self.claim(self.api.add("model-1", 1))
        self.assertEqual((status, answer["session"]), (200, {"grant": "g", "index": False, "links": True, "lab": ["pods"]}), self.last())
        room = offered.call_args.args[-1]
        self.assertEqual((given.call_args.args[-1], room.count("/")), (room, 1))
        self.assertIn(room, [r.repository for b in self.broker.settings.businesses if b.forge for r in b.forge.repositories if "ticket" in r.routes])

    def test_a_pod_where_a_model_runs_has_nothing_left_to_claim(self):
        first = self.api.add("model-1", 1)
        self.register()
        self.claim(first)
        self.register(run_id="42")
        for number in ("42", "41"):
            self.assertEqual((self.claim(first, number)[0], self.last()["reason"]), (403, "pod_claimed_before"))
        self.assertEqual(self.claim(self.api.add("model-2", 2), "42")[0], 200, "the run is still its own pod's")
        self.assertEqual(self.seconds(), [("pod_claimed_before", "42.1", "model-1"), ("pod_claimed_before", "41.1", "model-1")])

    def test_a_run_is_claimed_once_and_the_second_is_said(self):
        self.register()
        self.claim(self.api.add("thief", 1))
        self.assertEqual((self.claim(self.api.add("model-2", 2))[0], self.last()["reason"]), (403, "run_claimed_before"))
        self.assertEqual(self.seconds(), [("run_claimed_before", "41.1", "model-2")], "loud: the run whose start was taken fails, and it is told")
        self.now += forgeruns.ALARM_SECONDS + 1
        self.assertEqual(self.seconds(), [])

    def test_a_pod_that_dies_after_its_claim_ends_the_run_and_a_new_run_starts_clean(self):
        """Its run stays closed to every pod after it, whatever the forge does with the job; the engine's next run, of a new number,
        registers and is claimed by a new pod, with what the first had."""
        self.register()
        first = self.claim(self.api.add("model-1", 1))[1]
        self.now += 60
        for name, number in (("model-1", 1), ("model-2", 2)):
            self.assertEqual(self.claim(self.api.add(name, number))[0], 403, "never claimed twice")
        # The dead job started again is attempt 2: it registers nothing, so it fails at once.
        self.assertEqual((self.register(run_attempt="2")[0], self.last()["reason"]), (403, "not_the_first_attempt"))
        self.assertEqual(self.claim(self.api.add("model-3", 3), run_attempt="2"), (409, {"error": "not_registered"}))
        self.assertEqual(self.register(run_id="42")[0], 200)
        status, answer = self.claim(self.api.add("model-4", 4), "42")
        self.assertEqual((status, answer["token"]), (200, first["token"]))

    def test_a_restart_forgets_neither(self):
        pod = self.api.add("model-1", 1)
        self.register()
        self.register(run_id="42")
        self.claim(pod)
        kept, tickets = json.loads(json.dumps(self.broker.forge_runs.snapshot(self.now))), json.loads(json.dumps(self.broker.memory.snapshot(self.now)))
        self.broker.forge_runs = forgeruns.RunPods(self.broker.forge_runs.config, send=self.api, ask_forge=self.forge)
        self.broker.memory = broker.Memory()
        self.broker.memory.restore(tickets, self.now)
        self.assertEqual(self.broker.forge_runs.restore(kept, self.now), 2)
        self.assertEqual((self.claim(pod, "42")[0], self.last()["reason"]), (403, "pod_claimed_before"))
        self.assertEqual((self.claim(self.api.add("model-2", 2))[0], self.last()["reason"]), (403, "run_claimed_before"))
        self.assertEqual(self.claim(self.api.add("model-3", 3), "42")[0], 200)

    def test_a_run_nobody_registered_spends_nothing(self):
        pod = self.api.add("model-1", 1)
        for wrong in ({"run_id": "43"}, {"purpose": "review"}, {"run_attempt": "2"}):
            self.assertEqual(self.claim(pod, **wrong), (409, {"error": "not_registered"}), wrong)
        self.register()
        for bad in ({"run_id": 41}, {"run_id": "041"}, {"purpose": "../x"}, {"more": 1}):
            self.assertEqual((self.claim(pod, **bad)[0], self.last()["reason"]), (403, "bad_claim"), bad)
        self.assertEqual(self.claim(pod)[0], 200)
        self.assertEqual(self.seconds(), [])

    def test_a_registered_run_waits_no_longer_than_a_ticket(self):
        self.register()
        self.now += self.settings.ticket_lifetime_seconds + 1
        self.assertEqual((self.claim(self.api.add("model-1", 1))[0], self.last()["reason"]), (403, "expired_ticket"))


class Jobs(RunCase):
    def test_a_job_a_model_started_can_not_claim_a_waiting_run(self):
        """A model pushes a branch with a job of its own: a real, fresh pod of the right kind, and a real run, but not this one."""
        self.register()
        thief = self.api.add("thief", 1)
        self.assertEqual((self.claim(thief, job=self.forge.job(42))[0], self.last()["reason"]), (403, "another_run"))
        self.assertEqual(self.claim(thief, "42"), (409, {"error": "not_registered"}), "and its own was never registered")
        self.assertEqual(self.claim(self.api.add("model-1", 2))[0], 200, "the run is still its own job's")
        self.assertEqual(self.seconds(), [("another_run", "41.1", "thief")])

    def test_a_job_of_the_same_run_that_it_was_not_registered_for(self):
        self.register()
        self.assertEqual(self.claim(self.api.add("check", 1), job=self.forge.job(name="check the change")), (409, {"error": "not_registered"}))
        self.assertEqual(self.claim(self.api.add("model-1", 2))[0], 200)

    def test_what_the_forge_does_not_vouch_for_spends_nothing(self):
        self.register()
        pod = self.api.add("model-1", 1)
        self.assertEqual(self.claim(pod, job=self.forge.job(signed="forged"))[0], 503, "a wrong signature: the forge's 500, as for a job that ended")
        self.assertEqual(self.claim(pod, job=job_token(41, 999))[0], 503)
        for bad in ("x", "a.b.c", sign(run(), key="forge", kid="forge-1")):
            self.assertEqual((self.claim(pod, job=bad)[0], self.last()["reason"]), (403, "not_a_job_token"), bad)
        job = self.forge.job()
        self.forge.down = True
        self.assertEqual((self.claim(pod, job=job)[0], self.last()["reason"]), (503, "job_check_unavailable"))
        self.forge.down = False
        self.assertEqual(self.claim(pod, job=job)[0], 200)

    def test_a_wrong_address_or_a_forge_that_changed_its_words_lets_nobody_in(self):
        def cut_short(*_):
            raise http.client.IncompleteRead(b"")
        self.assertEqual(forgeruns.job_of(job_token(41, 1), FORGE["keys_url"], ROOM, cut_short), (None, "unavailable"))
        for status, raw in ((404, b"Not Found"), (200, b"{}"), (400, b"bad request"), (302, b""), (401, b"")):
            self.assertEqual(forgeruns.job_of(job_token(41, 1), FORGE["keys_url"], ROOM, lambda *a, s=status, r=raw: (s, r)), (None, "unavailable"), status)

    def test_one_claim_s_questions_have_one_deadline(self):
        clock, asked = [100.0], []

        def slow(url, token, timeout):
            asked.append(timeout)
            clock[0] += 3.5
            return self.forge(url, token, timeout)
        self.forge.tasks = [(1000 + n, "x") for n in range(250)]
        self.forge.tasks.append((1, "agent"))
        with mock.patch.object(forgeruns.time, "monotonic", lambda: clock[0]):
            self.assertEqual(forgeruns.job_of(job_token(41, 1), FORGE["keys_url"], ROOM, slow), (None, "unavailable"))
        self.assertEqual(asked, [6.0, 2.5])

    def test_an_answer_that_trickles_in_meets_the_deadline(self):
        """A real server that sends a byte at a time, for ever."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def trickle():
            try:
                peer, _ = server.accept()
                peer.recv(4096)
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                while True:
                    peer.sendall(b"x")
                    time.sleep(0.02)
            except OSError:
                pass
        threading.Thread(target=trickle, daemon=True).start()
        began = time.monotonic()
        with self.assertRaises(OSError):
            forgeruns._get(f"http://127.0.0.1:{server.getsockname()[1]}/", "t", 0.5)
        self.assertLess(time.monotonic() - began, 3)

    def test_a_busy_room_and_another_repositorys_job(self):
        job = self.forge.job()
        for n in range(60):
            self.forge.job(50 + n)
        self.assertEqual(forgeruns.job_of(job, FORGE["keys_url"], ROOM, self.forge), (("41", "agent"), None), "on the second page")
        self.forge.tasks[:0] = [(1000 + n, "x") for n in range(250)]
        self.assertEqual(forgeruns.job_of(job, FORGE["keys_url"], ROOM, self.forge), (None, "unavailable"), "not among the newest: not now, never `not yours`")
        answers = iter([(400, b"run-id does not match\n"), (404, b"")])
        self.assertEqual(forgeruns.job_of(job, FORGE["keys_url"], ROOM, lambda *a: next(answers)), (None, "another_repository"))


class Registers(RunCase):
    def test_what_registers_nothing(self):
        for why, changes in (("started_by_a_job", {"actor": "forgejo-actions"}), ("wrong_actor", {"actor": "somebody"}), ("not_the_first_attempt", {"run_attempt": "2"}),
                             ("wrong_purpose", {"purpose": "review"}), ("bad_account", {"account": None}), ("bad_account", {"account": 0}), ("bad_account", {"account": "1"}),
                             ("bad_account", {"account": True}), ("bad_job", {"job": None}), ("bad_job", {"job": "a/b"}), ("bad_run", {"run_id": "1" * 10}),
                             ("wrong_workflow", {"workflow_ref": f"{ROOM}/.forgejo/workflows/schedule.yml@refs/heads/main"}),
                             ("wrong_ref", {"ref": "refs/heads/evil", "sub": f"repo:{ROOM}:ref:refs/heads/evil", "workflow_ref": f"{ROOM}/{FILE}@refs/heads/evil"}),
                             ("wrong_event", {"event_name": "schedule", "actor": "forgejo-actions"})):
            self.assertEqual((self.register(**changes)[0], self.last()["reason"]), (403, why), changes)
        self.assertEqual(self.claim(self.api.add("model-1", 1))[0], 409, "none of them left anything to claim")

    def test_a_run_registers_once_for_each_purpose(self):
        self.assertEqual(self.register()[0], 200)
        self.assertEqual((self.register()[0], self.last()["reason"]), (403, "replayed_token"))
        self.assertEqual((self.register(iat=test_broker.NOW - 4)[0], self.last()["reason"]), (403, "ticket_already_issued"))

    def test_a_github_job_is_as_before_and_names_no_account(self):
        self.assertEqual(self.redeem(self.ticket())[1]["token"], test_broker.ACCOUNT_ONE)
        for account in (2, None, "2"):
            status, _ = self.ask(sign(claims(run_id="7")), body=json.dumps({"purpose": "author", "account": account}).encode())
            self.assertEqual((status, self.last()["reason"]), (403, "wrong_purpose"), account)

    def test_a_github_run_and_a_forge_run_of_one_number_are_two(self):
        self.ticket(run_id="41")
        self.assertEqual(self.register()[0], 200)


class Pods(RunCase):
    def test_only_the_companys_model_pods(self):
        self.register()
        for why, token in (("another namespace", self.api.add("a", 1, namespace="business-other")), ("another account", self.api.add("b", 2, account="desk")),
                           ("another audience", self.api.add("c", 3, audience="other")), ("no pod", self.api.add("d", 4, bound=False)), ("unknown", pod_token("x")),
                           ("the forge's own token", sign(run(), key="forge", kid="forge-1"))):
            self.assertEqual(self.claim(token)[0], 403, why)
        self.api.down = True
        model = self.api.add("model-1", 9)
        self.assertEqual((self.claim(model)[0], self.last()["reason"]), (503, "pod_review_unavailable"))
        self.api.down = False
        self.assertEqual(self.claim(model)[0], 200, "asked again, it is taken: nothing was spent")

    def test_the_configuration_is_strict(self):
        good = {"namespace": "business-example"}
        self.assertEqual(forgeruns.parse_forge_runs_config(json.dumps({"businesses": {"example": good}}), {"example"}).sites["example"],
                         forgeruns.RunSite("example", "business-example", "forge-run", AUDIENCE))
        self.assertEqual(forgeruns.parse_forge_runs_config(json.dumps({"businesses": {"example": dict(good, lab_account="shell-lab")}}), {"example"}).sites["example"].lab_account, "shell-lab")
        self.assertEqual(forgeruns.parse_forge_runs_config(json.dumps({"businesses": {"example": dict(good, arm64_account="forge-arm64")}}), {"example"}).sites["example"].arm64_account, "forge-arm64")
        self.assertEqual(forgeruns.parse_forge_runs_config(json.dumps({"businesses": {"example": dict(good, scan_account="forge-scan")}}), {"example"}).sites["example"].scan_account, "forge-scan")
        for bad in (*({"businesses": {"example": dict(good, lab_account="shell-lab", arm64_account="forge-arm64", scan_account=name)}}
                      for name in ("forge-run", "shell-lab", "forge-arm64", "default", "Not a name", True, None)),
                    {"businesses": {"example": dict(good, arm64_account="forge-run")}}, {"businesses": {"example": dict(good, arm64_account="default")}},
                    {"businesses": {"example": dict(good, arm64_account="same", lab_account="same")}}, {"businesses": {"example": dict(good, arm64_account=True)}},
                    {"businesses": {"example": dict(good, lab_account="forge-run")}}, {"businesses": {"example": dict(good, lab_account="default")}},
                    {"businesses": {"other": good}}, {"businesses": {"example": {}}}, {"businesses": {"example": dict(good, service_account="default")}},
                    {"businesses": {"example": dict(good, audience="https://kubernetes.default.svc")}}, {"businesses": {"example": dict(good, more=1)}},
                    {"businesses": {"example": good}, "api_server": "http://x"}, {"businesses": {"example": good, "second": dict(good, namespace="business-second")}}, []):
            with self.assertRaises(forgeruns.RunPodsConfigError, msg=bad):
                forgeruns.parse_forge_runs_config(json.dumps(bad), {"example", "second"})


class Off(RunCase):
    def test_without_the_configuration_no_forge_run_gets_anything(self):
        self.broker.forge_runs = forgeruns.RunPods()
        self.assertEqual((self.register()[0], self.last()["reason"]), (403, "no_forge_runs"))
        self.assertEqual((self.claim(self.api.add("model-1", 1))[0], self.last()["reason"]), (403, "no_ticket"))


if __name__ == "__main__":
    unittest.main()
