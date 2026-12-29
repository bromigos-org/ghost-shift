"""The MCP kit's publisher in the lab (cachepublisher.py; docs/caches.md): its pod proves itself with its projected
ServiceAccount token, may keep the kit of its own control repository, and nothing else. The API server and the object
storage are stand-ins. No network.

Run: python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import cachepublisher as cp  # noqa: E402
import test_cache  # noqa: E402
import test_forge_reads  # noqa: E402
import test_shift_controller as controller  # noqa: E402
from test_broker import sign  # noqa: E402
from test_cache import PIP_KEY, SHA, CacheCase, manifest  # noqa: E402

AUDIENCE, NAMESPACE = "agent-broker-example-kit", "kit-build-example"


def made_out_to(audience, name: str = "kit", iss: str = "https://kubernetes.default.svc.cluster.local") -> str:
    """A stand-in token that names its audience, as Kubernetes' projected ones and a forge's do."""
    body = base64.urlsafe_b64encode(json.dumps({"iss": iss, "aud": audience, "name": name}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{body}.signature"


PUBLISHER, ELSEWHERE, UNBOUND, OTHER = (made_out_to([AUDIENCE], name) for name in ("kit", "elsewhere", "kit-unbound", "other-account"))


def setUpModule():
    test_cache.setUpModule()
    test_forge_reads.setUpModule()


def publishing(test, answers: dict):
    """A configured publisher whose API server knows `answers`; the stand-in server."""
    api = controller.FakeApiServer()
    api.answers.update(answers)
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    own = os.path.join(folder.name, "token")
    with open(own, "w", encoding="ascii") as handle:
        handle.write(controller.OWN)
    found = cp.parse_publisher_config(json.dumps({"businesses": {"example": {"namespace": NAMESPACE}}}), {"example"})
    test.broker.cache_publisher = cp.Publisher(cp.PublisherConfig(found.sites, found.api_server, own), api)
    return api


def answer(**more):
    return controller.review_answer(**{"sa": "kit-publisher", "ns": NAMESPACE, "audiences": (AUDIENCE,), **more})


class Publishing(CacheCase):
    def setUp(self):
        super().setUp()
        self.api = publishing(self, {PUBLISHER: answer(), ELSEWHERE: answer(ns="somewhere"), UNBOUND: answer(bound=False), OTHER: answer(sa="kit-build")})

    def kit(self, **changes):
        return self.where(**{"repo": "agents", "ecosystem": "pip", "key": PIP_KEY, **changes})

    def test_it_keeps_the_kit_once_and_never_replaces_it(self):
        self.assertEqual(self.post("status", self.kit(), PUBLISHER), (200, {"exists": False}))
        status, answer = self.post("upload", {**self.kit(), "sha256": SHA, "bytes": 10}, PUBLISHER)
        self.assertEqual(status, 200, answer)
        self.assertIn(f"/sandbox-cache-example/agents/pip/amd64/{PIP_KEY}/{SHA}.tar.zst?", answer["url"])
        self.store_.objects[f"/sandbox-cache-example/agents/pip/amd64/{PIP_KEY}/{SHA}.tar.zst"] = b"x" * 10
        whole = manifest(repo="agents", ecosystem="pip", key=PIP_KEY, toolchain="python3.12")
        self.assertEqual(self.post("commit", whole, PUBLISHER)[0], 200)
        # The same token again (it lives ten minutes, a Job asks three times), and the key is taken.
        self.assertEqual(self.post("status", self.kit(), PUBLISHER), (200, {"exists": True}))
        self.assertEqual(self.post("upload", {**self.kit(), "sha256": "b" * 64, "bytes": 10}, PUBLISHER)[0], 409)
        self.assertEqual(self.post("commit", {**whole, "sha256": "b" * 64}, PUBLISHER)[0], 409)

    def test_another_kind_or_repository_is_refused_with_how_it_would_be_added(self):
        for what, more in (("status", {}), ("upload", {"sha256": SHA, "bytes": 10})):
            for ecosystem in ("go", "pnpm", "sandbox"):
                status, answer = self.post(what, {**self.kit(ecosystem=ecosystem), **more}, PUBLISHER)
                self.assertEqual((status, answer["error"]), (403, "not_built_in_the_lab"))
                self.assertIn("To add one", answer["reason"])
            status, answer = self.post(what, {**self.kit(repo="app"), **more}, PUBLISHER)
            self.assertEqual((status, answer["reason"]), (403, "The MCP kit is the control repository's own: repo agents, not app."))
        self.assertEqual(self.post("commit", manifest(), PUBLISHER)[0], 403)
        self.assertEqual(self.store_.calls, [], "refused before the store is asked")

    def test_nobody_else_is_the_publisher(self):
        for token in (ELSEWHERE, UNBOUND, OTHER, controller.CONTROLLER, controller.DESK, made_out_to([AUDIENCE], "unknown")):
            self.assertEqual(self.post("status", self.kit(), token)[0], 403, token)
        self.assertEqual(self.broker.handle("POST", "/v1/cache/lookup", {"authorization": f"Bearer {PUBLISHER}"}, "192.0.2.61",
                                            json.dumps({"repo": "agents", "ecosystem": "pip", "entries": [{"arch": "amd64", "key": PIP_KEY}]}).encode())[0], 403)
        self.api.down = True
        self.assertEqual(self.post("status", self.kit(), PUBLISHER)[0], 503)
        self.broker.cache_publisher = cp.Publisher()
        self.assertEqual(self.post("status", self.kit(), PUBLISHER)[0], 403, "no configuration, no publisher")

    def test_a_token_made_out_to_somebody_else_is_not_the_publishers_to_judge(self):
        """A run on the lab's forge brings the forge's own token: it goes on to the callers' check below, whatever that says."""
        judged = []
        verify = broker.verify_token
        self.addCleanup(setattr, broker, "verify_token", verify)
        broker.verify_token = lambda token, *rest: (judged.append(token), verify(token, *rest))[1]
        forge = made_out_to("agent-broker", iss="https://forge.example/api/actions")
        body = json.dumps({"repo": "agents", "ecosystem": "pip", "entries": [{"arch": "amd64", "key": PIP_KEY}]}).encode()
        for token in (forge, controller.CONTROLLER):
            self.broker.handle("POST", "/v1/cache/lookup", {"authorization": f"Bearer {token}"}, "192.0.2.61", body)
            self.post("status", self.kit(), token)
        self.assertEqual(judged, [forge, forge, controller.CONTROLLER, controller.CONTROLLER])
        self.post("status", self.kit(), PUBLISHER)
        self.assertEqual(len(judged), 4, "the publisher's own token is judged by the API server alone")

    def test_cache_yml_asks_as_before(self):
        self.assertEqual(self.post("status", self.where(ecosystem="go"), sign(test_cache.cache_claims()))[0], 200)


class Reading(test_forge_reads.Reads):
    """The forge's read door for the publisher; every test of the tick's reads runs again with a publisher configured."""

    def setUp(self):
        super().setUp()
        self.token = made_out_to([AUDIENCE])
        self.api = publishing(self, {self.token: answer()})

    def test_the_publisher_reads_its_own_repositorys_branch_and_files(self):
        self.said = (200, "", b'{"name": "main", "path": "scripts/mcp-pip.txt"}')
        own = "repos/" + broker_repository(self)
        for path, params in ((f"{own}/branches/main", {}), (f"{own}/contents/scripts/mcp-pip.txt", {"ref": "a" * 40})):
            self.assertEqual(self.post({"schema": 1, "path": path, "params": params}, self.token)[0], 200, path)
        self.assertEqual(len(self.calls), 2)
        for path in (f"{own}/pulls", f"{own}/issues", own, f"{own.rsplit('/', 1)[0]}/app/branches/main", f"{own.replace('/agents', '-work/agents')}/branches/main"):
            self.assertEqual(self.post({"schema": 1, "path": path, "params": {}}, self.token)[0], 403, path)
        self.assertEqual(self.post({"schema": 1, "path": "repos/elsewhere/agents/branches/main", "params": {}}, self.token)[0], 400)
        self.assertEqual(len(self.calls), 2, "refused before the forge is asked")

    def test_it_reads_the_forges_mirror_while_the_repository_lives_at_github(self):
        """As in the lab: the broker knows the homes, and the control repository has not moved."""
        own, homes = broker_repository(self), {}
        self.tokens.home_of = lambda _business, repository: homes.get(repository.lower(), "github")
        self.tokens.owners = {"example": own.split("/", 1)[0]}
        self.tokens.repos = {"example": frozenset({"example-org/app"})}      # whose ghosts work there: not this one
        self.said = (200, "", b'{"name": "main", "path": "scripts/mcp-pip.txt"}')
        branch, file = f"repos/{own}/branches/main", f"repos/{own}/contents/scripts/mcp-pip.txt"
        for home in ("github", None, "forge"):
            homes[own.lower()] = home
            for path, params in ((branch, {}), (file, {"ref": "a" * 40})):
                self.assertEqual(self.post({"schema": 1, "path": path, "params": params}, self.token)[0], 200, (home, path))
        self.assertEqual(len(self.calls), 6)
        homes.clear()
        for path in (f"repos/{own}/pulls", f"{branch.rsplit('/', 3)[0]}/app/branches/main"):
            self.assertEqual(self.post({"schema": 1, "path": path, "params": {}}, self.token)[0], 403, path)
        self.assertEqual(self.ask(branch)[0], 403, "the tick reads only what lives there, as before")
        self.tokens.owners = {"example": "somebody-else"}
        self.assertEqual(self.post({"schema": 1, "path": branch, "params": {}}, self.token)[0], 403, "the business's own alone")
        self.assertEqual(len(self.calls), 6)

    def test_a_token_that_only_says_so_is_refused(self):
        said = made_out_to(AUDIENCE)
        self.assertTrue(cp.meant_for(said, self.broker.cache_publisher.config))
        self.assertEqual(self.post({"schema": 1, "path": f"repos/{broker_repository(self)}/branches/main", "params": {}}, said)[0], 403)
        self.assertFalse(cp.meant_for(made_out_to("another"), self.broker.cache_publisher.config))
        self.assertEqual(self.calls, [])


def broker_repository(test) -> str:
    return next(b.repository for b in test.broker.settings.businesses if b.name == "example")


class Configuration(unittest.TestCase):
    def test_a_mistake_is_refused(self):
        def parse(entry, **more):
            return cp.parse_publisher_config(json.dumps({"businesses": {"example": entry}, **more}), {"example", "two"})
        self.assertEqual(parse({"namespace": "n"}).sites["example"], cp.PublisherSite("example", "n", "kit-publisher", AUDIENCE))
        for entry in ({}, {"namespace": "N"}, {"namespace": "n", "x": 1}, {"namespace": "n", "service_account": "default"}, {"namespace": "n", "audience": "kubernetes.default.svc"},
                      {"namespace": "n", "audience": "https://kubernetes.default.svc"}):
            with self.assertRaises(cp.PublisherConfigError, msg=entry):
                parse(entry)
        for text in ("x", "[]", '{"businesses": {"nobody": {"namespace": "n"}}}', '{"businesses": {}, "x": 1}', '{"businesses": {}, "api_server": "http://x"}',
                     '{"businesses": {"example": {"namespace": "n", "audience": "a"}, "two": {"namespace": "m", "audience": "a"}}}'):
            with self.assertRaises(cp.PublisherConfigError, msg=text):
                cp.parse_publisher_config(text, {"example", "two"})

    def test_a_start_reads_it(self):
        self.assertEqual(broker.LATER_FILES["cache-publisher"], ("BROKER_CACHE_PUBLISHER_CONFIG", cp.parse_publisher_config))


if __name__ == "__main__":
    unittest.main()
