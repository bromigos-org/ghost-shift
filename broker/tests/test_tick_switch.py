"""Whose tick counts: GitHub's or the lab forge's (ticks.py; docs/security.md, "Whose tick counts").

The forge's claims are those Forgejo 15.0.13 put in the tokens of runs of one
file started five ways, read on 22 December 2026 from a throwaway instance:
its own schedule (`actor` forgejo-actions, `event_name` schedule, the branch
bare), the engine's account, another account, and a job's own token (`actor`
forgejo-actions too, but `workflow_dispatch`). Only names and times changed.

What these tests hold:

  * one side at a time: for each switch, on every route the broker has, the
    side that counts gets what GitHub's tick gets today and the other 403;
  * on the forge only main's listed file, started by the engine or the forge's
    schedule, is the tick;
  * a shadow gets SHADOW_READS and 403 everywhere else;
  * a word that is missing, wrong or cannot work is `github`, said;
  * being the tick opens no run's route;
  * what a tick refused in the middle did not report, the other side's next
    tick is given.

Run: python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import re
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgeid  # noqa: E402
import test_broker  # noqa: E402
import ticks  # noqa: E402
from test_broker import AUDIENCE, CONFIG, KEYS, NOW, Source, claims, jwks, sign, tick_claims  # noqa: E402
from test_ledger_write import LINE, WORK, Base, writer  # noqa: E402
from test_broker import sessions_claims  # noqa: E402

ISSUER = "https://forge.example.invalid/api/actions"
REPO = "example-forge/agents"
TICK, SHADOW, SESSIONS = (f".forgejo/workflows/{name}.yml" for name in ("tick", "tick-shadow", "sessions-tick"))
FORGE = {"issuer": ISSUER, "keys_url": "http://forgejo-http.forgejo-example.svc.cluster.local:3000/api/actions/.well-known/keys", "dispatchers": ["example-engine"],
         "repositories": [{"repository": REPO, "branch": "main", "routes": {"tick": [TICK], "tick_shadow": [SHADOW], "sessions": [SESSIONS],
                                                                            "ledger_write": [".forgejo/workflows/work.yml"]}}]}
REQUEST = "a" * 32


def setUpModule():
    if "github" not in KEYS:
        test_broker.setUpModule()
    if "forge" not in KEYS:
        KEYS["forge"] = test_broker.rsa.generate_private_key(public_exponent=65537, key_size=2048)


def forged(file=TICK, **changes) -> dict:
    """A run of main's file, dispatched by the engine."""
    base = {"actor": "example-engine", "aud": AUDIENCE, "base_ref": "", "event_name": "workflow_dispatch", "exp": NOW + 3595, "head_ref": "", "iat": NOW - 5,
            "iss": ISSUER, "nbf": NOW - 5, "ref": "refs/heads/main", "ref_protected": "false", "ref_type": "branch", "repository": REPO,
            "repository_owner": "example-forge", "run_attempt": "1", "run_id": "2", "run_number": "2", "sha": "a2fb286527a5ce54b64f9f5c3f85254811f657aa",
            "sub": f"repo:{REPO}:ref:refs/heads/main", "workflow": file.rsplit("/", 1)[1], "workflow_ref": f"{REPO}/{file}@refs/heads/main"}
    base.update(changes)
    return base


def scheduled(file=TICK, **changes) -> dict:
    return forged(file, **{"event_name": "schedule", "actor": "forgejo-actions", "ref": "main", "ref_type": "", "sub": f"repo:{REPO}:ref:main",
                           "workflow_ref": f"{REPO}/{file}@main", **changes})


def configuration(tick=None, forge=FORGE) -> dict:
    config = copy.deepcopy(CONFIG)
    config["businesses"]["example"]["forge"] = copy.deepcopy(forge)
    if tick is not None:
        config["businesses"]["example"]["tick"] = tick
    return config


def every_route() -> list:
    """Every route the broker's main port answers, read from its router."""
    with open(broker.__file__, encoding="utf-8") as handle:
        text = handle.read()
    start = text.index("    def handle(self, method", text.index("\nclass Broker:"))
    router = text[start:text.index("\n    def ", start + 10)]
    found = set(re.findall(r'"(/v1/[a-z/-]+)"', router))
    for name in re.findall(r"target (?:==|in) ((?:[a-z_]+\.)?[A-Z][A-Z_]+)", router):
        value = eval("broker." + name)  # noqa: S307  (a constant's name from our own source)
        found |= {value} if isinstance(value, str) else set(value)
    return sorted(found)


class Ticks(Base):
    def setUp(self):
        super().setUp()
        self.count = 0
        send = self.broker.sessions.send
        self.broker.sessions.send = lambda url, headers, body, timeout, method="POST": (404, b"{}") if method == "GET" else send(url, headers, body, timeout)
        source = Source(jwks(("forge-1", KEYS["forge"])))
        self.broker.forge_keys = {"example": broker.Jwks(source, 3600, 21600, 30, clock=lambda: self.mono, log=lambda **f: self.lines.append(f))}

    def turn_to(self, switch, **more):
        self.broker.doors._yes.clear()          # long after anyone was told to act: the hand-over itself is test_tick_clock.py's
        self.broker.settings = broker.parse_config(json.dumps(configuration(switch, **more)))

    def ask(self, method, route, who, body=b"{}") -> tuple:
        """One call with a token of its own (each counts once)."""
        self.count += 1
        token = (sign(dict(who, iat=who["iat"] + self.count % 20, exp=who["exp"] + self.count), key="forge", kid="forge-1") if who.get("iss") == ISSUER
                 else sign(dict(who, jti=f"jti-{self.count}")))
        return self.broker.handle(method, route, {"authorization": f"Bearer {token}"}, "192.0.2.13", body if isinstance(body, bytes) else json.dumps(body).encode())

    def open_to(self, who) -> set:
        """The routes that do not refuse this identity itself (whatever they make of an empty request)."""
        found = set()
        for route in every_route():
            status = self.ask("POST", route, who)[0]
            if status == 405:
                status = self.ask("GET", route, who)[0]
            self.assertNotEqual(status, 405, route)
            if status != 403:
                found.add(route)
        return found

    def turn(self, who) -> tuple:
        return self.ask("POST", ticks.TURN_ROUTE, who)


class OneSide(Ticks):
    def setUp(self):
        super().setUp()
        self.turn_to("github")
        self.nobody = self.open_to(claims(job_workflow_ref=WORK, workflow_ref=WORK))      # answered before anyone is asked who they are
        self.today = self.open_to(tick_claims()) - self.nobody

    def test_the_walk_sees_the_tick_s_routes(self):
        self.assertLessEqual({"/v1/lead/pending", "/v1/lead/results", "/v1/holds", "/v1/sessions/ledger", "/v1/sessions/ledger/read", broker.LEDGER_SOURCE_ROUTE,
                              "/v1/feed", "/v1/admin/act", "/v1/admin/propose", "/v1/sessions/events", "/v1/plane/create", ticks.TURN_ROUTE}, self.today)
        self.assertFalse({"/v1/ticket", broker.LEDGER_WRITE_ROUTE, "/v1/observe", "/v1/schedule/ticket"} & self.today)

    def test_github(self):
        for who in (forged(), scheduled(), forged(SHADOW), forged(SESSIONS)):
            self.assertEqual(self.open_to(who) - self.nobody, set(), who["workflow_ref"])

    def test_shadow_is_github_s_tick_and_reads_for_the_shadow(self):
        self.turn_to("shadow")
        self.assertEqual(self.open_to(tick_claims()) - self.nobody, self.today)
        self.assertEqual(self.open_to(forged()) - self.nobody, set(), "the real tick's file is not the shadow's")
        got = self.open_to(forged(SHADOW)) - self.nobody
        self.assertLessEqual(got, set(ticks.SHADOW_READS))
        self.assertIn("/v1/sessions/ledger/read", got)
        self.assertEqual(self.open_to(scheduled(SHADOW)) - self.nobody, got)

    def test_a_shadow_reads_who_wrote_a_ticket_and_keeps_nothing_of_it(self):
        """December 27, 2026: refused the origins, the sandbox's shadow read no ticket of a repository that had moved."""
        self.turn_to("shadow")
        got = self.open_to(forged(SHADOW))
        self.assertLessEqual({"/v1/sessions/forge/origins/read", "/v1/sessions/forge/texts", "/v1/sessions/forge/texts/words"}, got)
        for writes in ("/v1/sessions/forge/origins/keep", "/v1/sessions/forge/origins/end", "/v1/sessions/forge/texts/unseen", "/v1/sessions/plan-answers", "/v1/sessions/ledger"):
            status, answer = self.ask("POST", writes, forged(SHADOW))[:2]
            self.assertEqual((status, answer["reason"]), (403, "forges_shadow_only_reads"), writes)

    def test_a_shadow_reads_what_runs_on_the_forge_and_begins_and_lets_go_of_nothing(self):
        """Without it its plan starts nothing that runs there, and says nothing about the tick that counts."""
        shown = []
        self.broker.run_chain = SimpleNamespace(show=lambda business, home, data: shown.append((business, home)) or (200, {"schema": 1, "chains": []}),
                                                hand_file=lambda business: "", site=lambda business: None)
        for switch, status in (("github", 403), ("shadow", 200), ("forge", 403)):
            self.turn_to(switch)
            for who in (forged(SHADOW), scheduled(SHADOW)):
                self.assertEqual(self.ask("POST", "/v1/chain/show", who, {"schema": 1, "hours": 48})[0], status, (switch, self.lines[-1]))
        self.assertEqual(shown, [("example", REPO)] * 2)
        self.turn_to("shadow")
        for route in ("start", "kept", "open"):
            self.assertEqual(self.ask("POST", f"/v1/chain/{route}", forged(SHADOW), {"schema": 1})[0], 403, route)
        for file in (TICK, SESSIONS):
            self.assertEqual(self.ask("POST", "/v1/chain/show", forged(file), {"schema": 1, "hours": 48})[0], 403, "the file of a tick that doesn't count now")
        self.assertEqual(len(shown), 2)

    def test_a_shadow_reads_the_bus_s_pull_requests_and_passes_the_request_on_as_it_came(self):
        """December 28, 2026: refused these, agents' shadow judged no pull request read."""
        sent, body = [], {"schema": 1, "after": 7, "since": "2026-12-27T00:00:00Z", "limit": 100}
        self.broker.sessions.send = lambda url, headers, raw, timeout, method="POST": sent.append((method, url.split("//", 1)[1].split("/", 1)[1], json.loads(raw))) or (200, b"{}")
        for switch, status in (("github", 403), ("shadow", 200), ("forge", 403)):
            self.turn_to(switch)
            for route in ("pull-requests", "lab-pulls"):
                self.assertEqual(self.ask("POST", f"/v1/sessions/bus/{route}", forged(SHADOW), body)[0], status, (switch, self.lines[-1]))
        self.assertEqual(sent, [("POST", "v1/bus/pull-requests", body), ("POST", "v1/bus/lab-pulls", body)])

    def test_a_shadow_that_asks_for_the_shells_places_takes_no_turn_of_the_tick_that_counts(self):
        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"],
                                                         "queries": {"shell_places": "every set"}}), {"example"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=lambda url, timeout: b'{"status": "success", "data": {"resultType": "vector", "result": []}}')
        self.turn_to("shadow")
        for who, status in ((forged(SHADOW), 200), (tick_claims(), 200), (forged(SHADOW), 429), (tick_claims(), 429)):
            self.assertEqual(self.ask("POST", "/v1/shell-places", who, {"schema": 1})[0], status, self.lines[-1])

    def test_forge(self):
        self.turn_to("forge")
        # GitHub's tick mints its reads itself; the forge's asks for them (GITHUB_ROUTE).
        self.assertEqual(self.open_to(forged()) - self.nobody, self.today | {ticks.GITHUB_ROUTE}, "exactly what GitHub's tick may do, no more")
        self.assertEqual(self.open_to(scheduled()) - self.nobody, self.today | {ticks.GITHUB_ROUTE})
        self.assertEqual(self.open_to(tick_claims()) - self.nobody, set())
        self.assertEqual(self.open_to(sessions_claims()) - self.nobody, set(), "GitHub's session run has a schedule of its own")
        self.assertEqual(self.open_to(forged(SHADOW)) - self.nobody, set())
        session = self.open_to(forged(SESSIONS)) - self.nobody
        self.assertTrue(session)
        self.assertLessEqual(session, set(broker.SESSIONS_ROUTES))

    def test_nothing_is_asked_of_github_about_it(self):
        self.turn_to("forge")
        self.source.fail = True
        self.broker.jwks = broker.Jwks(self.source, 3600, 21600, 30, clock=lambda: self.mono, log=lambda **f: None)
        before = self.source.calls
        for route in sorted(self.today):
            self.assertNotIn(self.ask("GET" if route.endswith("/pending") else "POST", route, forged())[0], (403, 405, 503), route)
        self.assertEqual(self.source.calls, before)

    def test_a_run_that_began_on_github_still_finishes(self):
        """The switch is the tick's: a run's ticket and its ledger lines are as before."""
        interval = {"source": "dual", "from": "2026-12-20T00:00:00Z"}
        for switch in ticks.SWITCHES:
            self.turn_to(switch)
            self.assertEqual(self.ask("POST", "/v1/ticket", claims(), {"purpose": "author"})[0], 200, switch)
            self.broker.memory = broker.Memory()
            self.assertEqual(self.ask("POST", broker.LEDGER_WRITE_ROUTE, writer(), {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": interval})[0], 200, switch)


class WhoGetsIn(Ticks):
    def test_only_main_s_file_started_by_the_engine_or_the_schedule(self):
        self.turn_to("forge")
        self.assertEqual(self.turn(forged())[0], 200)
        self.assertEqual(self.turn(scheduled())[0], 200)
        evil = dict(ref="refs/heads/evil", sub=f"repo:{REPO}:ref:refs/heads/evil", workflow_ref=f"{REPO}/{TICK}@refs/heads/evil")
        for why, who in {
            "started_by_a_job": forged(actor="forgejo-actions"),
            "wrong_actor": forged(actor="wraith"),
            "wrong_ref": forged(**evil),
            "started_again": forged(run_attempt="2"),
            "wrong_event": forged(event_name="push"),
            "wrong_workflow": forged(".forgejo/workflows/other.yml"),
            "unknown_repository": forged(repository="example-forge/other", workflow_ref=f"example-forge/other/{TICK}@refs/heads/main"),
        }.items():
            self.assertEqual(self.turn(who)[0], 403, why)
            self.assertEqual(self.lines[-1]["reason"], why)
        self.assertEqual(self.turn(forged(workflow_ref=f"{REPO}/.github/workflows/tick.yml@refs/heads/main"))[0], 403, "GitHub's folder is not the forge's")
        self.assertEqual(self.turn(scheduled(actor="example-engine"))[0], 403, "a schedule is the forge's own")
        self.assertEqual(self.turn(forged(ref="main", ref_type="", sub=f"repo:{REPO}:ref:main", workflow_ref=f"{REPO}/{TICK}@main"))[0], 403,
                         "the bare branch is a schedule's alone")
        self.assertEqual(self.turn(scheduled(event_name="pull_request", base_ref="main", head_ref="evil"))[0], 403)

    def test_a_tick_s_token_is_no_run_s(self):
        """The tick's file is refused where a run's is wanted, and a run's file where the tick's is."""
        self.turn_to("forge")
        interval = {"source": "dual", "from": "2026-12-20T00:00:00Z"}
        self.assertEqual(self.ask("POST", "/v1/ticket", forged(), {"purpose": "author"})[0], 403)
        self.assertEqual(self.ask("POST", broker.LEDGER_WRITE_ROUTE, forged(), {"schema": 1, "ledger": "runs", "lines": [LINE], "interval": interval})[0], 403)
        self.assertEqual(self.turn(forged(".forgejo/workflows/work.yml"))[0], 403)

    def test_a_token_counts_once_and_one_from_before_the_start_not_at_all(self):
        self.turn_to("forge")
        token = {"authorization": f"Bearer {sign(forged(), key='forge', kid='forge-1')}"}
        self.assertEqual(self.broker.handle("POST", ticks.TURN_ROUTE, token)[0], 200)
        self.assertEqual(self.broker.handle("GET", "/v1/lead/pending", token)[0], 403)
        self.broker.started = NOW - 10.0
        status, answer = self.turn(forged())
        self.assertEqual((status, answer["error"]), (503, "restarting"), "the process before this one may have taken it")

    def test_another_s_keys(self):
        self.turn_to("forge")
        token = sign(forged(), key="github", kid="key-1")
        self.assertEqual(self.broker.handle("POST", ticks.TURN_ROUTE, {"authorization": f"Bearer {token}"})[0], 403)


class OneFileForBoth(Ticks):
    """tick.yml is the tick, what begins chains, and what writes tickets and reads logs on the forge: all the tick's to do,
    and only while its side counts."""

    def with_routes(self, **routes):
        forge = copy.deepcopy(FORGE)
        forge["repositories"][0]["routes"].update(routes)
        return broker.parse_config(json.dumps(configuration("forge", forge=forge))).businesses[0].forge

    def test_the_tick_s_file_may_do_these_too(self):
        forge = self.with_routes(chain_start=[TICK], forge_issue=[TICK], forge_log=[TICK])
        for who in (forged(), scheduled()):
            for route in ("tick", *forgeid.TICKS_TOO):
                self.assertEqual(forgeid.check(who, forge, route)[1], "", route)

    def test_no_other_tick_s_file_and_no_other_route(self):
        for routes in ({"chain_start": [SHADOW]}, {"chain_start": [SESSIONS]}, {"chain_start": [TICK, SHADOW]}, {"chain": [TICK]}, {"chain_show": [TICK]}, {"ledger_write": [TICK]},
                       {"tick_shadow": [TICK], "chain_start": [TICK]},
                       {"forge_issue": [SHADOW]}, {"forge_issue": [SESSIONS]}, {"forge_issue": [TICK, SHADOW]}, {"forge_log": [SHADOW]}, {"forge_log": [SESSIONS]}):
            with self.subTest(routes=routes), self.assertRaises(broker.ConfigError):
                self.with_routes(**routes)

    def ticket(self, who, route="/v1/forge/issue") -> tuple:
        body = ({"repo": "app", "action": "comment", "key": "a" * 64, "as": "engine", "issue": 100001, "text": "hi"} if route.endswith("issue")
                else {"repo": "app", "task": 7, "bytes": 1000})
        return self.ask("POST", route, who, body)

    def at_the_forge(self, switch):
        """A repository lives on the forge, and what the broker would do there is only noted."""
        forge = copy.deepcopy(FORGE)
        forge["repositories"][0]["routes"].update(forge_issue=[TICK], forge_log=[TICK])
        self.turn_to(switch, forge=forge)
        self.done = []
        self.broker.homes = SimpleNamespace(home_of=lambda business, repository, now: "forge")
        self.broker.forge_issues = SimpleNamespace(write=lambda business, repository, asked, by, scope=None, own=None: self.done.append(by) or ({"id": 1}, "written"))
        self.broker.forge_logs = SimpleNamespace(private=lambda business, repository: True, tail=lambda *a, **k: self.done.append("log") or ({"text": "x"}, "read"))

    def test_only_the_side_that_counts_writes_a_ticket_or_reads_a_log(self):
        sides = {"github": tick_claims(), "forge": forged()}
        for switch, counts in (("github", "github"), ("shadow", "github"), ("forge", "forge")):
            for route in ("/v1/forge/issue", "/v1/forge/log"):
                for side, who in sides.items():
                    with self.subTest(switch=switch, route=route, side=side):
                        self.at_the_forge(switch)
                        status, answer = self.ticket(who, route)
                        if side == counts:
                            self.assertNotEqual(status, 403, answer)
                            self.assertEqual(len(self.done), 1)
                            continue
                        self.assertEqual((status, answer["reason"], answer["side"], answer["switch"]),
                                         (403, "githubs_tick_is_off" if side == "github" else "forges_tick_is_off", side, switch))
                        self.assertEqual(self.done, [], "nothing reaches the forge")

    def test_a_run_s_pass_is_asked_nothing(self):
        """Work goes on across the switch: a run GitHub's tick started before it still writes on its ticket."""
        for switch in ("github", "forge"):
            for place, workflow in (("github", "work.yml"), ("forge", "work.yml")):
                self.at_the_forge(switch)
                business = self.broker.settings.businesses[0]
                self.broker.prove_writer = lambda token, route, now: broker.ProvenRun(business, place, REPO, workflow, "7", "1", {}, None, broker.runpass.Scope(("app",), issue=100001))
                self.assertEqual(self.ticket(forged())[0], 200, (switch, place))
                self.assertEqual(self.done, [f"{workflow}#7"])


class TheWord(Ticks):
    def switch(self, tick, **more) -> ticks.Switch:
        return broker.parse_config(json.dumps(configuration(tick, **more))).businesses[0].tick

    def test_missing_is_github_and_says_nothing(self):
        self.assertEqual(self.switch(None), ticks.Switch("github", ""))
        self.assertEqual(broker.parse_config(json.dumps(CONFIG)).businesses[0].tick, ticks.Switch("github", ""))

    def test_a_wrong_word_is_github_and_is_said(self):
        for word in ("Forge", "forge ", "both", "", 1, True, ["forge"], {"side": "forge"}):
            found = self.switch(word)
            self.assertEqual(found.side, "github", word)
            self.assertIn("GitHub's tick counts", found.said)
        self.assertEqual(self.switch({"a": 1}).side, "github")
        nothing = json.loads(json.dumps(configuration("forge")))
        nothing["businesses"]["example"]["tick"] = None
        self.assertEqual(broker.parse_config(json.dumps(nothing)).businesses[0].tick.side, "github")
        self.assertTrue(broker.parse_config(json.dumps(nothing)).businesses[0].tick.said)

    def test_a_word_that_cannot_work_is_github_and_is_said(self):
        bare = copy.deepcopy(FORGE)
        bare["repositories"][0]["routes"] = {"ledger_write": [".forgejo/workflows/work.yml"]}
        self.assertIn("`tick_shadow`", self.switch("shadow", forge=bare).said)
        self.assertIn("no workflow file for `tick`", self.switch("forge", forge=bare).said)
        half = copy.deepcopy(FORGE)
        del half["repositories"][0]["routes"]["sessions"]
        self.assertEqual(self.switch("forge", forge=half).side, "github", "GitHub's session run would stop with none in its place")
        self.assertIn("`sessions`", self.switch("forge", forge=half).said)
        with mock.patch.object(broker, "LEDGER_PLACE_FIELD", ""):
            found = self.switch("forge")
            self.assertEqual(found.side, "github")
            self.assertIn("cannot tell a forge run's number", found.said)
            self.assertEqual(self.switch("shadow").side, "shadow", "a shadow writes no line")

    def test_the_lab_s_check_refuses_it_and_a_start_does_not(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("BROKER_")}
        path = os.path.join(self.dir.name, "config.json")
        for word, code in (("shadow", 0), ("shaddow", 2)):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(configuration(word), handle)
            out = subprocess.run([sys.executable, broker.__file__, "--check-config"], capture_output=True, text=True, timeout=60,
                                 env=dict(env, BROKER_CONFIG=path, BROKER_STATE_DIR="", BROKER_ACCOUNTS_DIR=self.dir.name))
            self.assertEqual(out.returncode, code, out.stdout + out.stderr)
        self.assertIn("shaddow", out.stdout)

    def test_a_tick_s_file_is_nothing_else_s(self):
        for routes in ({"tick": [TICK], "tick_shadow": [TICK]}, {"tick": [TICK], "ledger_write": [TICK]}):
            raw = copy.deepcopy(FORGE)
            raw["repositories"][0]["routes"] = routes
            with self.assertRaises(forgeid.ForgeIdError):
                forgeid.parse(raw, "forge")
        with self.assertRaises(forgeid.ForgeIdError):
            forgeid.parse(dict(FORGE, model_repositories=[REPO]), "forge")
        two = copy.deepcopy(FORGE)
        two["repositories"].append({"repository": "example-forge/other", "branch": "main", "routes": {"tick": [TICK]}})
        with self.assertRaises(forgeid.ForgeIdError):
            forgeid.parse(two, "forge")
        other = copy.deepcopy(FORGE)
        other["repositories"][0]["branch"] = "evil"
        with self.assertRaises(broker.ConfigError):
            self.switch("forge", forge=other)


class InTheMiddle(Ticks):
    def test_what_a_refused_tick_did_not_report_the_other_side_is_given(self):
        """GitHub's tick has fetched the lead's request and acted on it; the switch turns; its report is refused. The request
        is still there for the forge's tick, whose report is the one that counts."""
        self.turn_to("github")
        self.assertTrue(self.broker.lead._pending is not None)
        text = json.dumps({"request_id": REQUEST, "key": f"lead/{REQUEST}"})
        self.broker.lead._pending.setdefault("example", {})[REQUEST] = (self.now, text)
        served = json.loads(self.ask("GET", "/v1/lead/pending", tick_claims())[1])
        self.assertEqual([r["request_id"] for r in served["requests"]], [REQUEST])
        self.assertEqual(self.turn(tick_claims())[1], {"schema": 1, "turn": True, "side": "github", "switch": "github"})
        self.turn_to("forge")
        status, answer = self.turn(tick_claims())
        self.assertEqual((status, answer), (403, {"error": "forbidden", "reason": "githubs_tick_is_off", "side": "github", "switch": "forge"}))
        report = {"results": [{"request_id": REQUEST, "outcome": "propose", "rule": "policy.default", "repo": "app", "issue": 7}]}
        self.assertEqual(self.ask("POST", "/v1/lead/results", tick_claims(), report)[0], 403)
        again = json.loads(self.ask("GET", "/v1/lead/pending", forged())[1])
        self.assertEqual([r["request_id"] for r in again["requests"]], [REQUEST])
        status, answer = self.ask("POST", "/v1/lead/results", forged(), report)
        self.assertEqual(status, 200, answer)
        self.assertEqual(json.loads(self.ask("GET", "/v1/lead/pending", forged())[1])["requests"], [])

    def test_the_tick_s_own_step_reads_these_answers(self):
        """scripts/tick_turn.py, which decides whether Act runs, against this broker."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        import tick_turn  # noqa: PLC0415
        for switch, who, act in (("github", tick_claims(), True), ("shadow", tick_claims(), True), ("forge", tick_claims(), False),
                                 ("github", forged(), False), ("shadow", forged(), False), ("shadow", forged(SHADOW), False), ("forge", forged(), True)):
            self.turn_to(switch)
            place = {"AGENT_RUN_PLACE": "forge"} if who.get("iss") == ISSUER else {}
            for says in ("counts", "asks"):
                with mock.patch.dict(os.environ, place), mock.patch.object(tick_turn.lead_tick, "_broker", return_value="http://broker:8080"):
                    yes, words = tick_turn.turn(mock.Mock(github_tick=says), lambda broker, path, bearer, body, wait_for: self.ask("POST", path, who, body))
                self.assertEqual(yes, act, (switch, says, who["workflow_ref"], words))

    def test_a_shadow_costs_no_request_its_turn(self):
        self.turn_to("shadow")
        self.broker.lead._pending.setdefault("example", {})[REQUEST] = (self.now, json.dumps({"request_id": REQUEST}))
        self.assertEqual(self.ask("GET", "/v1/lead/pending", forged(SHADOW))[1]["reason"], "forges_shadow_only_reads")
        self.assertEqual(self.broker.lead._last_served.get("example", {}), {})


class ForgeReads(Ticks):
    def test_the_shadow_reads_the_forge_s_repositories(self):
        asked = []
        self.broker.egress.forge = SimpleNamespace(read=lambda business, read, mirror=False: (asked.append((business, read.repo)), (b"{}", "ok"))[1])
        self.turn_to("shadow")
        self.assertEqual(self.ask("POST", "/v1/forge/read", forged(SHADOW), {"schema": 1, "path": "repos/example-org/app/pulls"})[0], 200, self.lines[-1])
        self.assertEqual(asked, [("example", "app")])
        self.assertEqual(self.ask("POST", "/v1/forge/read", forged(), {"schema": 1, "path": "repos/example-org/app/pulls"})[0], 403)


class Ledgers(Ticks):
    LINES = {"schema": 1, "ledger": "runs", "lines": [LINE]}

    def test_a_forge_s_line_says_so(self):
        self.turn_to("forge")
        self.assertEqual(self.ask("POST", "/v1/sessions/ledger", forged(), self.LINES)[0], 200)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "tick.yml", "run": 2, "place": "forge", "repository": None})
        self.assertEqual(self.ask("POST", broker.LEDGER_SOURCE_ROUTE, forged(), {"schema": 1, "ledger": "waits", "source": "store"})[0], 200)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "tick.yml", "run": 2, "place": "forge", "repository": None})
        self.assertEqual(self.ask("POST", "/v1/sessions/ledger", forged(SESSIONS), self.LINES)[0], 200)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "sessions-tick.yml", "run": 2, "place": "forge", "repository": None})

    def test_none_is_written_while_the_store_cannot_be_told(self):
        self.turn_to("forge")
        with mock.patch.object(broker, "LEDGER_PLACE_FIELD", ""):
            self.assertEqual(self.ask("POST", "/v1/sessions/ledger", forged(), self.LINES)[0], 403)
            self.assertEqual(self.ask("POST", broker.LEDGER_SOURCE_ROUTE, forged(), {"schema": 1, "ledger": "waits", "source": "store"})[0], 403)
        self.assertEqual(self.calls, [])

    def test_github_s_lines_are_as_they_were(self):
        self.turn_to("shadow")
        self.assertEqual(self.ask("POST", "/v1/sessions/ledger", tick_claims(), self.LINES)[0], 200)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "tick.yml", "run": 999001})


class Said(Ticks):
    def test_the_log_and_the_doctor_s_block_name_the_side(self):
        self.turn_to("forge")
        self.turn(forged())
        self.assertEqual((self.lines[-1]["place"], self.lines[-1]["forge_workflow"], self.lines[-1]["run_id"]), ("forge", TICK, "2"))
        self.turn(tick_claims())
        self.turn(tick_claims())
        self.turn(forged(actor="forgejo-actions"))
        block = self.broker.doors.observed("example", self.broker.settings.businesses[0].tick)
        self.assertEqual((block["switch"], block["said"], set(block["let_in"])), ("forge", "", {"forge"}))
        self.assertEqual([(r["side"], r["why"], r["count"], r["run"]) for r in block["refused"]],
                         [("forge", "started_by_a_job", 1, "2.1"), ("github", "githubs_tick_is_off", 2, "999001.1")])
        self.assertEqual(self.broker.doors.observed("empty", ticks.Switch())["refused"], [])

    def test_a_spent_token_and_another_file_s_run_say_nothing(self):
        self.turn_to("forge")
        token = {"authorization": f"Bearer {sign(forged(), key='forge', kid='forge-1')}"}
        word = lambda: self.broker.doors.observed("example", self.broker.settings.businesses[0].tick)  # noqa: E731
        self.assertEqual(self.broker.handle("POST", ticks.TURN_ROUTE, token)[0], 200)
        came = word()["let_in"]
        self.now += 60
        self.assertEqual(self.broker.handle("POST", ticks.TURN_ROUTE, token)[0], 403)
        self.assertEqual(word()["let_in"], came)
        self.assertEqual(self.turn(forged(".forgejo/workflows/work.yml"))[0], 403)
        self.assertEqual(word()["refused"], [], "no tick's file")

    def test_a_session_run_is_no_sign_of_a_tick(self):
        self.turn_to("forge")
        self.assertNotEqual(self.ask("POST", "/v1/sessions/ledger", forged(SESSIONS), Ledgers.LINES)[0], 403)
        self.assertEqual(self.broker.doors.observed("example", self.broker.settings.businesses[0].tick)["let_in"], {})


if __name__ == "__main__":
    unittest.main()
