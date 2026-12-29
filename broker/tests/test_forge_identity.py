"""A run on the lab's own forge, by the token the forge signed (forgeid.py;
docs/security.md, "A run on the forge").

The claims below are what Forgejo 15.0.13 put in the tokens of four runs of
one workflow file with `enable-openid-connect: true`, read on 22 December 2026
from a throwaway instance: one dispatched on main, one that file's copy on a
branch, dispatched there, one of a pull request, one of its schedule. Only the
names, the times and the audience are changed; a test key signs them here.

What these tests hold:

  * main's dispatched run may write its ledger lines, with its workflow and
    run stamped by the broker (`Write`);
  * main's own file started with a job's token (its `actor`), the branch's
    copy, a pull request, another repository, another file, a
    tag named like the branch, and a schedule on a route no schedule may use
    are refused, whatever else is right (`Refusals`);
  * a scheduled run names its branch bare: taken for a schedule alone
    (`Schedule`);
  * the forge's token is checked with that forge's keys and GitHub's with
    GitHub's, never the other's; each counts once, though it has no `jti`; no
    keys, no answer (`Keys`);
  * the configuration is strict, and without `forge` nothing changes (`Config`).

Run: python3 -m unittest discover -s broker/tests -v
"""

import copy
import importlib.util
import itertools
import json
import os
import sys
import unittest
import unittest.mock
from dataclasses import replace
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgeid  # noqa: E402
import test_broker  # noqa: E402
from test_broker import AUDIENCE, CONFIG, KEYS, NOW, Source, b64, jwks, sign  # noqa: E402
from test_ledger_write import INTERVAL, LINE, Base, writer  # noqa: E402

ISSUER = "https://forge.example.invalid/api/actions"
OTHER = "https://forge.other.invalid/api/actions"
REPO = "example-forge/agents"
SHA = "2f623f27c3af132eb24d61d80840749946064d8f"
FILE = ".forgejo/workflows/work.yml"
FORGE = {"issuer": ISSUER, "keys_url": "http://forgejo-http.forgejo-example.svc.cluster.local:3000/api/actions/.well-known/keys", "dispatchers": ["example-engine"],
         "repositories": [{"repository": REPO, "branch": "main", "routes": {"ledger_write": [FILE, ".forgejo/workflows/schedule.yml"]}}]}


# A start line of run 41: the store takes a writer's own run only.
MINE = dict(LINE, body=LINE["body"].replace("999401", "41"))


def setUpModule():
    if "github" not in KEYS:
        test_broker.setUpModule()


def run(**changes) -> dict:
    """main's file, dispatched on main."""
    base = {"actor": "example-engine", "aud": AUDIENCE, "base_ref": "", "event_name": "workflow_dispatch", "exp": NOW + 3595, "head_ref": "", "iat": NOW - 5,
            "iss": ISSUER, "nbf": NOW - 5, "ref": "refs/heads/main", "ref_protected": "false", "ref_type": "branch", "repository": REPO,
            "repository_owner": "example-forge", "run_attempt": "1", "run_id": "41", "run_number": "37", "sha": SHA,
            "sub": f"repo:{REPO}:ref:refs/heads/main", "workflow": "work.yml", "workflow_ref": f"{REPO}/{FILE}@refs/heads/main"}
    base.update(changes)
    return base


def branch_copy() -> dict:
    """The same file on a branch, dispatched there: what a job can do with the token Forgejo gives it."""
    return run(ref="refs/heads/evil", sub=f"repo:{REPO}:ref:refs/heads/evil", workflow_ref=f"{REPO}/{FILE}@refs/heads/evil")


def pull_request() -> dict:
    return run(event_name="pull_request", base_ref="main", head_ref="evil", ref="refs/pull/1/head", ref_type="", sub=f"repo:{REPO}:pull_request",
               workflow_ref=f"{REPO}/{FILE}@refs/pull/1/head")


def scheduled() -> dict:
    return run(event_name="schedule", actor="forgejo-actions", ref="main", ref_type="", sub=f"repo:{REPO}:ref:main", workflow_ref=f"{REPO}/{FILE}@main")


def configured(forge=FORGE) -> dict:
    config = copy.deepcopy(CONFIG)
    config["businesses"]["example"]["forge"] = copy.deepcopy(forge)
    return config


def moved_in(case, repository=REPO, files=("work.yml", "review.yml", "schedule.yml")):
    """The case's broker knows the forge, and lets main's runs of these files in `repository` ask for a pass. Returns what
    signs for such a run: `(file, **claims)`, each token one of its own."""
    if "forge" not in KEYS:
        KEYS["forge"] = test_broker.rsa.generate_private_key(public_exponent=65537, key_size=2048)
    there = copy.deepcopy(FORGE)
    there["repositories"] = [{"repository": repository, "branch": "main", "routes": {"ledger_pass": [f".forgejo/workflows/{name}" for name in files]}}]
    forge = next(b.forge for b in broker.parse_config(json.dumps(configured(there))).businesses if b.name == "example")
    case.broker.settings = replace(case.broker.settings, businesses=tuple(replace(b, forge=forge) if b.name == "example" else b for b in case.broker.settings.businesses))
    case.broker.forge_keys = {"example": broker.Jwks(Source(jwks(("forge-1", KEYS["forge"]))), 3600, 21600, 30, clock=lambda: 0.0, log=lambda **_fields: None)}
    signed = itertools.count(5)

    def token(name="work.yml", **changes) -> str:
        return sign(run(**{"repository": repository, "repository_owner": repository.split("/")[0], "sub": f"repo:{repository}:ref:refs/heads/main", "iat": NOW - next(signed), "workflow": name,
                           "workflow_ref": f"{repository}/.forgejo/workflows/{name}@refs/heads/main", **changes}), key="forge", kid="forge-1")
    return token


class ForgeCase(Base):
    def setUp(self):
        super().setUp()
        if "forge" not in KEYS:
            KEYS["forge"] = test_broker.rsa.generate_private_key(public_exponent=65537, key_size=2048)
        settings = broker.parse_config(json.dumps(configured()))
        self.broker.settings = settings
        self.forge_source = Source(jwks(("forge-1", KEYS["forge"])))
        self.broker.forge_keys = {"example": broker.Jwks(self.forge_source, 3600, 21600, 30, clock=lambda: self.mono, log=lambda **f: self.lines.append(f))}

    def token(self, claims, key="forge", kid="forge-1") -> str:
        return sign(claims, key=key, kid=kid)

    def write(self, token, ledger="runs", line=MINE) -> int:
        return self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": ledger, "lines": [line], "interval": INTERVAL}, token)[0]

    def why(self) -> str:
        return [entry for entry in self.lines if entry.get("event") == "sessions_ledger_write"][-1]["reason"]


def store():
    """The session store's own code, under a name of its own (as test_connections.py loads it)."""
    name = "store_for_broker_tests"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions", "sessions.py"))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


class Write(ForgeCase):
    def test_main_s_run_writes_with_its_workflow_and_run_stamped(self):
        self.assertEqual(self.write(self.token(run())), 200, self.lines)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "work.yml", "run": 41, "place": "forge", "repository": None})
        self.assertEqual(self.calls[-1]["headers"]["Session-Tenant"], "example")
        # What the store itself says of that very body: kept, and refused were the line another run's.
        at = datetime(2026, 12, 22, 10, 0, 6, tzinfo=timezone.utc)
        self.assertEqual([line.get("error") for line in store().check_ledger_lines(self.calls[-1]["body"], at)["lines"]], [None])
        self.assertEqual(self.write(self.token(run(run_id="42"))), 200)
        self.assertEqual([line.get("error") for line in store().check_ledger_lines(self.calls[-1]["body"], at)["lines"]], ["wrong_writer"])
        said = [entry for entry in self.lines if entry.get("event") == "sessions_ledger_write"][-2]
        self.assertEqual((said["repository"], said["run_id"], said["workflow"]), (REPO, "41", f"{REPO}/{FILE}@refs/heads/main"))

    def test_a_ledger_takes_its_own_workflows_here_too(self):
        self.assertEqual((self.write(self.token(run()), "waits"), self.why()), (403, "not_its_ledger"))
        self.assertEqual((self.write(self.token(run(run_id="42")), "lead"), self.why()), (403, "not_its_ledger"))
        self.assertEqual(self.calls, [])
        # Reviews takes a run's other lines (a question, a kept review). A verdict sent this way is refused by the store, which is
        # told that the run is the forge's: its way is a route of its own (sessions/sessions.py `_verdict_line`, `verdict_route`).
        self.assertEqual(self.write(self.token(run(run_id="43")), "reviews"), 200)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "work.yml", "run": 43, "place": "forge", "repository": None})

    def test_github_s_jobs_write_as_before(self):
        self.assertEqual(self.write(sign(writer()), line=LINE), 200)
        self.assertEqual(self.calls[-1]["body"]["writer"], {"workflow": "work.yml", "run": 999401})
        self.assertEqual(self.forge_source.calls, 0, "the forge is not asked about GitHub's token")

    def test_a_forge_run_is_taken_by_no_other_route(self):
        for route, body in (("/v1/ticket", {"purpose": "author"}), ("/v1/feed", {"schema": 1}), (broker.LEDGER_SOURCE_ROUTE, {"schema": 1, "ledger": "waits", "source": "dual"}),
                            ("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": []}), ("/v1/sessions/ledger/read", {"schema": 1, "ledger": "runs", "months": ["2026-12"]}),
                            ("/v1/sessions/events", {"schema": 1, "events": []}), (broker.PLANE_ITEM_ROUTE, {"ref": "ticket 1", "label": "ghost-ready"})):
            self.assertEqual(self.post(route, body, self.token(run()))[0], 403, route)
        self.assertEqual(self.calls, [])


class Refusals(ForgeCase):
    def test_what_is_not_main_s_run_of_a_listed_file(self):
        tag = run(ref="refs/tags/main", ref_type="tag", sub=f"repo:{REPO}:ref:refs/tags/main", workflow_ref=f"{REPO}/{FILE}@refs/tags/main")
        for label, claims, why in (
                ("the file's copy on a branch", branch_copy(), "wrong_ref"),
                ("that copy, its ref said to be main's", dict(branch_copy(), ref="refs/heads/main"), "wrong_ref"),
                ("that copy, its ref and sub said to be main's", dict(run(), workflow_ref=f"{REPO}/{FILE}@refs/heads/evil"), "wrong_workflow"),
                ("a pull request", pull_request(), "wrong_event"),
                ("a dispatch that names a pull request's branches", run(base_ref="main", head_ref="evil"), "wrong_event"),
                ("a dispatch with no word of them", {k: v for k, v in run().items() if k != "head_ref"}, "wrong_event"),
                ("a tag named main", tag, "wrong_ref"),
                ("a push to main", run(event_name="push"), "wrong_event"),
                ("a called workflow", run(event_name="workflow_call"), "wrong_event"),
                ("a schedule, on a route that takes none", scheduled(), "wrong_event"),
                ("a dispatch that names its branch as a schedule does", dict(scheduled(), event_name="workflow_dispatch", actor="example-engine"), "wrong_ref"),
                ("another repository", run(repository="example-forge/app", sub="repo:example-forge/app:ref:refs/heads/main",
                                           workflow_ref=f"example-forge/app/{FILE}@refs/heads/main"), "unknown_repository"),
                ("another repository's name in the claim alone", run(repository="example-forge/app"), "unknown_repository"),
                ("the repository in another case", run(repository=REPO.upper()), "unknown_repository"),
                ("another owner", run(repository_owner="someone"), "wrong_owner"),
                ("a file not listed", run(workflow_ref=f"{REPO}/.forgejo/workflows/other.yml@refs/heads/main"), "wrong_workflow"),
                ("GitHub's folder on the forge", run(workflow_ref=f"{REPO}/.github/workflows/work.yml@refs/heads/main"), "wrong_workflow"),
                ("main's own file, dispatched with a job's token", run(actor="forgejo-actions"), "started_by_a_job"),
                ("dispatched by somebody else", run(actor="someone"), "wrong_actor"), ("by the engine's name in another case", run(actor="Example-Engine"), "wrong_actor"),
                ("by nobody", {k: v for k, v in run().items() if k != "actor"}, "wrong_actor"),
                ("no run", run(run_id="0"), "bad_run"), ("a run that is not text", run(run_id=41), "bad_run"), ("no attempt", run(run_attempt=""), "bad_run"),
                ("no commit", run(sha=""), "bad_commit"),
                ("another audience", run(aud="http://elsewhere"), "wrong_audience"), ("a list of audiences", run(aud=[AUDIENCE]), "wrong_audience"),
                ("an old token", run(iat=NOW - 400, nbf=NOW - 400), "too_old"), ("an expired one", run(exp=NOW - 60), "expired"),
                ("one of the future", run(iat=NOW + 120, nbf=NOW - 5), "issued_in_the_future"), ("no times", run(exp=None), "bad_times")):
            with self.subTest(label):
                self.assertEqual((self.write(self.token(claims)), self.why()), (403, why))
        self.assertEqual(self.calls, [], "nothing reached the store")

    def test_a_protected_ref_is_never_asked_for_or_believed(self):
        self.assertEqual(self.write(self.token(run(ref_protected="false"))), 200)
        self.assertEqual(self.write(self.token(dict(branch_copy(), ref_protected="true"))), 403)


class Schedule(ForgeCase):
    def setUp(self):
        super().setUp()
        kept = dict(forgeid.ROUTES)
        self.addCleanup(lambda: (forgeid.ROUTES.clear(), forgeid.ROUTES.update(kept)))
        forgeid.ROUTES["ledger_write"] = ("schedule", "workflow_dispatch")

    def test_a_schedule_names_its_branch_bare_and_nothing_else_does(self):
        forge = self.broker.settings.businesses[0].forge
        self.assertEqual(forgeid.check(scheduled(), forge, "ledger_write")[1], "")
        self.assertEqual(forgeid.check(dict(scheduled(), iss=OTHER), forge, "ledger_write"), (None, "wrong_issuer"))
        self.assertEqual(forgeid.check(run(event_name="schedule", actor="forgejo-actions"), forge, "ledger_write"), (None, "wrong_ref"))
        self.assertEqual(forgeid.check(dict(scheduled(), actor="example-engine"), forge, "ledger_write"), (None, "wrong_actor"))
        self.assertEqual(forgeid.check(dict(scheduled(), ref="evil", sub=f"repo:{REPO}:ref:evil", workflow_ref=f"{REPO}/{FILE}@evil"), forge, "ledger_write"),
                         (None, "wrong_ref"))
        self.assertEqual(forgeid.check(dict(scheduled(), event_name="workflow_dispatch", actor="example-engine"), forge, "ledger_write"), (None, "wrong_ref"))


class Keys(ForgeCase):
    def test_each_issuer_s_token_with_its_own_keys_only(self):
        self.assertEqual((self.write(self.token(run(), key="github")), self.why()), (403, "bad_signature"))
        self.assertEqual((self.write(sign(writer(), key="forge", kid="forge-1")), self.why()), (403, "unknown_key"))
        self.assertEqual((self.write(self.token(run(iss=OTHER))), self.why()), (403, "unknown_key"), "an issuer nobody configured is asked of GitHub's keys")
        self.assertEqual((self.write(sign(run(iss=broker.ISSUER))), self.why()), (403, "no_token_id"), "GitHub's token has a jti, always")
        self.assertEqual((self.write(sign(run(iss=broker.ISSUER, jti="x"))), self.why()), (403, "unknown_repository"))
        self.assertEqual(self.calls, [])

    def test_only_rs256_and_an_unaltered_text(self):
        for header in ({"alg": "none"}, {"alg": "HS256"}):
            self.assertEqual((self.write(sign(run(), key="forge", kid="forge-1", header=header)), self.why()), (403, "alg_not_allowed"))
        head, _body, signature = self.token(branch_copy()).split(".")
        self.assertEqual((self.write(f"{head}.{b64(json.dumps(run()).encode())}.{signature}"), self.why()), (403, "bad_signature"))

    def test_each_token_once_though_it_has_no_id(self):
        token = self.token(run())
        self.assertEqual(self.write(token), 200)
        self.assertEqual((self.write(token), self.why()), (403, "replayed_token"))
        # The signature's last character has bits nobody reads: the same token written another way is still that token.
        letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        twin = token[:-1] + letters[letters.index(token[-1]) ^ 1]
        self.assertEqual((self.write(twin), self.why()), (403, "replayed_token"))
        self.assertEqual(self.write(self.token(run(iat=NOW - 4, nbf=NOW - 4))), 200, "asked again a second later")
        self.assertEqual(len(self.calls), 2)

    def test_two_of_one_second_are_two_with_a_word_of_their_own(self):
        one, two = (self.token(run(aud=f"{AUDIENCE}#{word * 32}")) for word in "ab")
        self.assertEqual([self.write(token) for token in (one, two)], [200, 200])
        self.assertEqual((self.write(one), self.why()), (403, "replayed_token"), "each still counts once")
        for said in (f"{AUDIENCE}#", f"{AUDIENCE}#{'a' * 31}", f"{AUDIENCE}#{'a' * 33}", f"{AUDIENCE}#{'A' * 32}", f"{AUDIENCE}#{'a' * 32}\n", f"{AUDIENCE}#{'a' * 32}#{'a' * 32}",
                     f"#{'a' * 32}", f"{AUDIENCE}/x#{'a' * 32}", f"https://elsewhere.example#{'a' * 32}", [f"{AUDIENCE}#{'a' * 32}"], None):
            self.assertEqual((self.write(self.token(run(aud=said))), self.why()), (403, "wrong_audience"), said)
        self.assertEqual((self.write(sign(writer(aud=f"{AUDIENCE}#{'a' * 32}"))), self.why()), (403, "wrong_audience"), "GitHub's tokens have an id: no word there")

    def test_a_token_the_broker_before_this_one_may_have_taken_is_asked_for_again(self):
        # Used, then the broker starts anew with an empty memory, and may be configured otherwise.
        ahead = broker.RUN_TOKEN_AHEAD_SECONDS
        wide, narrow = (replace(self.broker.settings, leeway_seconds=n) for n in (120, 0))
        for token, dated in ((self.token(run()), NOW - 5), (self.token(run(iat=NOW + ahead, nbf=NOW)), NOW + ahead), (sign(writer()), NOW - 5)):
            self.broker.feeds.tokens, self.broker.started, self.broker.settings = broker.UsedTokens(), 0.0, wide
            self.assertEqual(self.write(token), 200, dated)
            self.broker.feeds.tokens, self.broker.started, self.broker.settings = broker.UsedTokens(), NOW + 0.5, narrow
            self.now = NOW + ahead + 1
            status, raw = self.post(broker.LEDGER_WRITE_ROUTE, {"schema": 1, "ledger": "runs", "lines": [MINE], "interval": INTERVAL}, token)
            self.assertEqual((status, raw["error"], self.why()), (503, "restarting", "before_start"), dated)
            self.now = NOW
        self.broker.started, self.broker.settings = 0.0, wide
        self.assertEqual((self.write(self.token(run(iat=NOW + ahead + 1, nbf=NOW))), self.why()), (403, "issued_in_the_future"), "whatever the leeway")
        self.assertEqual(len(self.calls), 3)
        self.broker.started = NOW - 60
        self.assertEqual(self.write(self.token(run())), 200, "one asked for well after the start")

    def test_no_keys_is_no_answer_and_never_a_yes(self):
        self.forge_source.fail = True
        self.assertEqual((self.write(self.token(run())), self.why()), (503, "signing_keys_unavailable"))
        self.broker.forge_keys = {}
        self.assertEqual(self.write(self.token(run())), 503)
        self.assertEqual(self.write(sign(writer())), 200, "GitHub's are its own")
        self.assertEqual(len(self.calls), 1)

    def test_a_proven_run_says_whose_it_is(self):
        found, theirs = self.broker.prove_run(self.token(run()), "ledger_write", NOW), self.broker.prove_run(sign(writer()), "ledger_write", NOW)
        self.assertEqual((found.place, found.workflow, found.repository, found.run_id), ("forge", "work.yml", REPO, "41"))
        self.assertEqual((theirs.place, theirs.workflow, theirs.spend), ("github", "work.yml", theirs.claims["jti"]))
        self.assertNotEqual(found.spend, theirs.spend)
        for token in (self.token(run()), sign(writer())):
            with self.assertRaises(broker.Refused):
                self.broker.prove_run(token, "no_such_route", NOW)

    def test_a_run_s_key_is_never_github_s(self):
        found = broker.forge_run(run(), self.broker.settings, "ledger_write")
        self.assertEqual((found.key, found.repository, found.workflow, found.sha, found.business.name), ("forge-41.1", REPO, FILE, SHA, "example"))
        with self.assertRaises(broker.Refused):
            broker.forge_run(run(), self.broker.settings, "ticket")


class Config(unittest.TestCase):
    def refused(self, change):
        forge = copy.deepcopy(FORGE)
        change(forge)
        with self.assertRaises(broker.ConfigError):
            broker.parse_config(json.dumps(configured(forge)))

    def test_strict(self):
        self.assertEqual(broker.parse_config(json.dumps(configured())).businesses[0].forge.repositories[0].routes["ledger_write"][0], FILE)
        self.assertIsNone(broker.parse_config(json.dumps(CONFIG)).businesses[0].forge)
        one = FORGE["repositories"][0]
        for change in (lambda f: f.update(more=1), lambda f: f.pop("issuer"), lambda f: f.pop("dispatchers"), lambda f: f.update(dispatchers=[]),
                       lambda f: f.update(dispatchers="example-engine"), lambda f: f.update(dispatchers=["example-engine", "Forgejo-Actions"]), lambda f: f.update(issuer="https://forge.example.invalid"),
                       lambda f: f.update(keys_url="http://forge.example.invalid/api/actions/.well-known/keys"),
                       lambda f: f.update(keys_url="https://user@forge.example.invalid/api/actions/.well-known/keys"),
                       lambda f: f.update(repositories=[]), lambda f: f.update(repositories=[one, dict(one, repository=REPO.upper())]),
                       lambda f: f.update(repositories=[dict(one, branch="refs/heads/main")]), lambda f: f.update(repositories=[dict(one, branch="a/b")]),
                       lambda f: f.update(repositories=[dict(one, routes={})]), lambda f: f.update(repositories=[dict(one, routes={"everything": [FILE]})]),
                       lambda f: f.update(repositories=[dict(one, routes={"ledger_write": [".github/workflows/work.yml"]})]),
                       lambda f: f.update(repositories=[dict(one, routes={"ledger_write": [FILE, FILE]})]),
                       lambda f: f.update(repositories=[dict(one, routes={"ledger_write": []})])):
            self.refused(change)

    def test_a_limited_repository_and_what_it_may_be_about(self):
        chains = {"repository": "example-forge/trial", "branch": "main", "routes": {"chain": [FILE]}, "only": {"kinds": ["review"], "repositories": ["App"]}}
        def with_(**changes):
            return lambda f: f.update(repositories=[*FORGE["repositories"], {**chains, **changes}])
        taken = copy.deepcopy(FORGE)
        with_()(taken)
        found = broker.parse_config(json.dumps(configured(taken))).businesses[0].forge
        self.assertTrue(forgeid.limited(found, "example-forge/trial"))
        for repo, kind, yes in (("app", "review", True), ("APP", None, True), ("app", "work", False), ("agents", "review", False), (None, "review", False), ("", None, False),
                                (["app"], None, False), ("example-forge/app", None, False)):
            self.assertIs(forgeid.may(found, "example-forge/trial", repo, kind), yes, (repo, kind))
        self.assertTrue(forgeid.may(found, REPO, "anything", "work") and forgeid.may(found, REPO, None), "the business's own is as before")
        self.assertFalse(forgeid.limited(found, REPO))
        for home in ("example-forge/unknown", "example-forge/TRIAL"):
            self.assertFalse(forgeid.may(found, home, "app", "review"), "one the configuration doesn't have")
        self.assertFalse(forgeid.may(None, REPO, "app"))
        good = chains["only"]
        for only in ({}, [], None, {**good, "more": 1}, {**good, "kinds": []}, {**good, "repositories": []}, {**good, "repositories": ["app", "APP"]}, {**good, "repositories": ["a/b"]},
                     {**good, "repositories": "app"}, {**good, "kinds": ["*"]}, {**good, "repositories": ["*"]}):
            self.refused(with_(only=only))
        self.refused(with_(branch="trunk"))
        for route in set(forgeid.ROUTES) - set(forgeid.LIMITED_ROUTES):
            self.refused(with_(routes={"chain": [FILE], route: [FILE]}))

    def test_a_trial_s_repository_with_the_whole_of_a_work_chain(self):
        """What the canary's repository is listed for (docs/security.md): its chain, its passes, its checks and its pull request."""
        work = lambda *steps: [f".forgejo/workflows/work{step}.yml" for step in steps]  # noqa: E731
        trial = {"repository": "example-forge/trial", "branch": "main", "only": {"kinds": ["work"], "repositories": ["trial-work"]}, "routes": {
            "chain": work("", "-verify", "-judge", "-decide", "-finish"), "ledger_pass": work("", "-verify", "-finish"),
            "forge_checks": work("-judge", "-finish"), "forge_pull": work("-finish")}}
        taken = copy.deepcopy(FORGE)
        taken["repositories"] = [*FORGE["repositories"], trial]
        found = broker.parse_config(json.dumps(configured(taken))).businesses[0].forge
        self.assertEqual({name: list(files) for name, files in found.repositories[-1].routes.items()}, trial["routes"])
        for asks in ("forge_checks", "forge_pull"):
            with unittest.mock.patch.object(forgeid, "LIMITED_ROUTES", tuple(r for r in forgeid.LIMITED_ROUTES if r != asks)):
                self.refused(lambda f: f.update(repositories=taken["repositories"]))

    def test_the_model_jobs_repository_may_use_no_route(self):
        there = "example-forge/runs"
        apart = dict(FORGE, model_repositories=[there])
        settings = broker.parse_config(json.dumps(configured(apart)))
        with self.assertRaises(broker.Refused) as refused:
            broker.forge_run(run(repository=there, sub=f"repo:{there}:ref:refs/heads/main", workflow_ref=f"{there}/{FILE}@refs/heads/main"), settings, "ledger_write")
        self.assertEqual(refused.exception.reason, "unknown_repository")
        for name in (there, there.upper()):
            listed = {"repository": name, "branch": "main", "routes": {"ledger_write": [FILE]}}
            self.refused(lambda f: f.update(model_repositories=[there], repositories=[*FORGE["repositories"], listed]))
        # What a model's run may use is `ticket` alone, which gives its caller nothing (forgeruns.py); and only such a repository's runs may.
        def room(routes, models=(there,), more=()):
            return lambda f: f.update(model_repositories=list(models), repositories=[*FORGE["repositories"], {"repository": there, "branch": "main", "routes": routes}, *more])
        ticket = {"ticket": [FILE]}
        allowed = copy.deepcopy(FORGE)
        room(ticket)(allowed)
        broker.parse_config(json.dumps(configured(allowed)))
        self.refused(room(dict(ticket, ledger_write=[FILE])))
        self.refused(room(ticket, models=()))
        self.refused(room(ticket, models=(there, "example-forge/more"), more=({"repository": "example-forge/more", "branch": "main", "routes": ticket},)))
        self.refused(lambda f: f.update(model_repositories=there))
        self.refused(lambda f: f.update(model_repositories=["no-owner"]))

    def test_several_repositories_each_with_its_own_routes(self):
        runs = {"repository": "example-forge/runs", "branch": "trunk", "routes": {"ledger_write": [FILE]}}
        settings = broker.parse_config(json.dumps(configured(dict(FORGE, repositories=[*FORGE["repositories"], runs]))))
        there = dict(repository="example-forge/runs", ref="refs/heads/trunk", sub="repo:example-forge/runs:ref:refs/heads/trunk",
                     workflow_ref=f"example-forge/runs/{FILE}@refs/heads/trunk")
        self.assertEqual(broker.forge_run(run(**there), settings, "ledger_write").repository, "example-forge/runs")
        with self.assertRaises(broker.Refused):
            broker.forge_run(run(**dict(there, workflow_ref="example-forge/runs/.forgejo/workflows/schedule.yml@refs/heads/trunk")), settings, "ledger_write")

    def test_two_businesses_never_share_a_forge(self):
        config = configured()
        second = config["businesses"]["second"] = dict(copy.deepcopy(config["businesses"]["example"]), repository_id="77", repository="second/agents")
        keys = "/api/actions/.well-known/keys"
        own = {"issuer": OTHER, "keys_url": f"http://forgejo-http.forgejo-second.svc.cluster.local:3000{keys}"}
        for change in ({}, {"issuer": ISSUER}, {"keys_url": FORGE["keys_url"]}, {"keys_url": f"http://forgejo-http.forgejo-example.svc:3000{keys}"}):
            second["forge"] = dict(FORGE, **{**own, **change}) if change else copy.deepcopy(FORGE)
            with self.assertRaises(broker.ConfigError):
                broker.parse_config(json.dumps(config))
        self.assertEqual(forgeid.keys_place(f"https://forge.example.org{keys}"), forgeid.keys_place(f"https://forge.example.org:443{keys}"))
        second["forge"] = dict(FORGE, **own)
        self.assertEqual(len(broker.parse_config(json.dumps(config)).businesses), 3)


if __name__ == "__main__":
    unittest.main()
