"""`bromigos connect github` end to end against a stand-in GitHub: the real
receiver (connect.py), the real account broker's code (broker.py, its stop
port: what the App reads, and whether an App is held and alive), and the real
dev Vault with the receiver's token on exactly the lab's policy
(connections-receiver.hcl). Only GitHub and the lab's copy of the entries
into the broker's files (the secret store's sync) stand in.

The stand-in GitHub answers as GitHub's REST API does for what these paths
use: the manifest's conversion (no token, the code once), the App's own
calls with its RS256 JWT checked against the App's public key (`GET /app`,
`GET /app/installations`, `GET /app/installations/{id}`, an installation
token), and an installation's repositories. It keeps Apps, their keys,
installations and their repository selection, and can delete an App or
fail as GitHub does (a 5xx, a rate limit, no answer).

What it runs, each through both return trips the browser makes:
  * create, then install, then the listing;
  * resume: an install started from the App's own page (no state), then the
    next run finds the installation itself; and an App never installed;
  * replace: the App deleted on GitHub, retired and made again in one run,
    with a create-only write after the retire (KV v2: check-and-set 0 works
    again once the metadata is destroyed);
  * no retire on a failure to ask GitHub; a retire abandoned before Create;
  * all repositories, and the control repository, as the owners' listing
    says them.

What it can't cover: GitHub's real pages (the manifest form, the name
GitHub may refuse as taken), the browser's own name resolution, the lab's
secret-store sync timing, and Kubernetes auth (a token with the policy
stands in).
"""

import base64
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import unittest
import urllib.parse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

HERE = os.path.dirname(os.path.abspath(__file__))
BROKER_DIR = os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker")
sys.path.insert(0, os.path.dirname(HERE))
if BROKER_DIR not in sys.path:
    sys.path.append(BROKER_DIR)

import connect as C  # noqa: E402
import sessions as S  # noqa: E402
from test_connect import GITHUB_API, KEYS, LAN, POLICY, ROOT, VAULT, Harness  # noqa: E402

import broker as B  # noqa: E402
import egress as E  # noqa: E402

ORG = "bromigos-example"
BELL = "s" * 48


def _b64d(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


class StandInGitHub:
    """GitHub, for the egress App's paths. The receiver calls it at
    GITHUB_API (`github_api_url`), the broker at egress.GITHUB_API."""

    def __init__(self):
        self.apps, self.codes, self.installations, self.tokens = {}, {}, {}, {}
        self.repos = {ORG: ["agents", "app", "site", "old-experiment"]}
        self.fault = None          # an HTTP status for GET /app, or "unreachable"
        self.calls = []
        self.next_app, self.next_installation = 7001, 91001

    # ---- the owner's clicks
    def create(self, manifest: dict, org: str) -> str:
        """Create GitHub App on the manifest's page: a code for the browser."""
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        app_id, self.next_app = self.next_app, self.next_app + 1
        slug = re.sub(r"[^a-z0-9]+", "-", manifest["name"].lower()).strip("-") + f"-{app_id}"
        self.apps[app_id] = {"id": app_id, "slug": slug, "name": manifest["name"], "owner": org, "key": key,
                             "permissions": dict(manifest["default_permissions"]), "deleted": False,
                             "setup_url": manifest["setup_url"], "redirect_url": manifest["redirect_url"]}
        code = "v1." + secrets.token_hex(20)
        self.codes[code] = app_id
        return code

    def install(self, app_id: int, org: str, selection="selected", repositories=("app", "agents")) -> int:
        number, self.next_installation = self.next_installation, self.next_installation + 1
        self.installations[number] = {"id": number, "app": app_id, "account": org, "selection": selection,
                                      "repositories": list(self.repos[org]) if selection == "all" else list(repositories)}
        return number

    def setup_return(self, app_id: int, number: int, install_url: str = "") -> str:
        """Where GitHub sends the browser after Install: the App's setup URL with
        installation_id and setup_action, and `state` only when the install
        page's own address carried one."""
        query = {"installation_id": str(number), "setup_action": "install"}
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(install_url).query)).get("state") if install_url else None
        if state:
            query["state"] = state
        return self.apps[app_id]["setup_url"] + "?" + urllib.parse.urlencode(query)

    def delete(self, app_id: int) -> None:
        self.apps[app_id]["deleted"] = True
        for number in [n for n, i in self.installations.items() if i["app"] == app_id]:
            del self.installations[number]

    # ---- the API
    def _app_of(self, headers: dict):
        """The App a JWT is signed by (its `iss`), checked against its key; None, or the status GitHub answers."""
        match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)", headers.get("Authorization", ""))
        if match is None:
            return 401
        claims = json.loads(_b64d(match.group(2)))
        app = self.apps.get(int(claims.get("iss", 0)))
        if app is None or app["deleted"]:
            return 404                              # GitHub: an App that isn't there (deleted)
        try:
            app["key"].public_key().verify(_b64d(match.group(3)), f"{match.group(1)}.{match.group(2)}".encode(), padding.PKCS1v15(),
                                           hashes.SHA256())
        except InvalidSignature:
            return 401
        if not claims["iat"] <= time.time() <= claims["exp"]:
            return 401
        return app

    def __call__(self, method, url, headers, body, timeout=15.0):
        path = re.sub(r"\A(" + re.escape(GITHUB_API) + "|" + re.escape(E.GITHUB_API) + ")", "", url)
        self.calls.append((method, path))
        m = re.fullmatch(r"/app-manifests/([^/]+)/conversions", path)
        if m and method == "POST":
            app_id = self.codes.pop(urllib.parse.unquote(m.group(1)), None)
            if app_id is None or "Authorization" in headers:
                return 404, b'{"message":"Not Found"}'
            app = self.apps[app_id]
            pem = app["key"].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                           serialization.NoEncryption()).decode()
            return 201, json.dumps({"id": app_id, "slug": app["slug"], "name": app["name"], "owner": {"login": app["owner"]},
                                    "permissions": app["permissions"], "pem": pem, "client_secret": "cs_x", "webhook_secret": "ws_x"}).encode()
        if path.startswith("/installation/repositories"):
            found = self.tokens.get(headers.get("Authorization", "").removeprefix("Bearer "))
            if found is None or found not in self.installations:
                return 401, b'{"message":"Bad credentials"}'
            inst = self.installations[found]
            page = int(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query)).get("page", 1))
            names = inst["repositories"][(page - 1) * 100:page * 100]
            return 200, json.dumps({"total_count": len(inst["repositories"]), "repositories": [
                {"name": n, "owner": {"login": inst["account"]}} for n in names]}).encode()
        if path == "/app" and self.fault is not None:
            if self.fault == "unreachable":
                raise E.MintError("github_unreachable")
            return self.fault, json.dumps({"message": "API rate limit exceeded" if self.fault in (403, 429) else "Server Error"}).encode()
        app = self._app_of(headers)
        if not isinstance(app, dict):
            return app, b'{"message":"Integration not found"}'
        if method == "GET" and path == "/app":
            return 200, json.dumps({"id": app["id"], "slug": app["slug"], "name": app["name"], "owner": {"login": app["owner"]}}).encode()
        if method == "GET" and path.startswith("/app/installations?"):
            return 200, json.dumps([{"id": n, "account": {"login": i["account"]}, "repository_selection": i["selection"]}
                                    for n, i in self.installations.items() if i["app"] == app["id"]]).encode()
        m = re.fullmatch(r"/app/installations/([0-9]+)(/access_tokens)?", path)
        if m:
            inst = self.installations.get(int(m.group(1)))
            if inst is None or inst["app"] != app["id"]:
                return 404, b'{"message":"Not Found"}'
            if m.group(2) and method == "POST":
                token = "ghs_" + secrets.token_hex(18)
                self.tokens[token] = inst["id"]
                return 201, json.dumps({"token": token, "expires_at": "2099-01-01T00:00:00Z", "account": {"login": inst["account"]}}).encode()
            return 200, json.dumps({"id": inst["id"], "account": {"login": inst["account"]}, "permissions": app["permissions"],
                                    "repository_selection": inst["selection"]}).encode()
        return 404, b'{"message":"Not Found"}'


class FeedsOf:
    """The broker's newest status feed for the company: its project list."""

    def __init__(self, repos):
        self.repos = list(repos)

    def document(self, business=None):
        feed = {"business": business, "control_repo": f"{ORG}/agents", "repos": self.repos}
        return json.dumps({"schema": 1, "feeds": [{"business": business, "received_at": "x", "feed": feed}]}).encode()


@unittest.skipUnless(VAULT and ROOT, "SESSIONS_TEST_VAULT_ADDR and SESSIONS_TEST_VAULT_TOKEN are not set")
class StandIn(Harness):
    @classmethod
    def setUpClass(cls):
        with open(POLICY, encoding="utf-8") as handle:
            policy = handle.read()
        cls.root = lambda self_, method, path, body=None: C._http(method, f"{VAULT}/v1/{path}", {"X-Vault-Token": ROOT, "Content-Type": "application/json"},
                                                                  json.dumps(body).encode() if body is not None else None)
        status, raw = cls.root(None, "GET", "sys/mounts")
        assert status == 200, raw
        if "example-secrets/" not in json.loads(raw)["data"]:
            status, raw = cls.root(None, "POST", "sys/mounts/example-secrets", {"type": "kv", "options": {"version": "2"}})
            assert status in (200, 204), raw
        status, _ = cls.root(None, "PUT", "sys/policies/acl/connections-receiver", {"policy": policy})
        assert status in (200, 204), status
        status, raw = cls.root(None, "POST", "auth/token/create", {"policies": ["connections-receiver"], "ttl": "15m", "no_default_policy": True})
        assert status == 200, raw
        cls.vault_token = json.loads(raw)["auth"]["client_token"]

    def more_settings(self, d: str) -> dict:
        with open(os.path.join(d, "stop_bell"), "w", encoding="ascii") as handle:
            handle.write(BELL)
        return {"public_bases": [LAN], "stop_bell": {"token_file": os.path.join(d, "stop_bell"),
                                                     "brokers": {"bromigos": "http://agent-broker.agent-broker.svc.cluster.local:8088"}}}

    def setUp(self):
        super().setUp()
        self.hub = StandInGitHub()
        self.apps_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.apps_dir, True)
        settings = B.parse_config(json.dumps({"audience": "http://agent-broker.test:8080", "businesses": {"bromigos": {
            "repository_owner_id": "1000001", "repository_id": "2000002", "repository": f"{ORG}/agents", "default_branch": "main",
            "workflows": {".github/workflows/work.yml": ["author"]}}}}))
        jwks = B.Jwks(lambda: b'{"keys":[]}', settings.jwks_ttl_seconds, settings.jwks_max_stale_seconds, settings.jwks_refetch_seconds)
        self.broker = B.Broker(settings=settings, accounts_dir=self.apps_dir, jwks=jwks, log=lambda **f: None,
                               egress=E.EgressDesk(None, "", self.apps_dir, send=self.hub))
        self.broker.egress.held_back = self.broker.control_held_back
        self.broker.feeds = FeedsOf(["app", "site", "agents"])       # Bromigos: its ghosts work in its control repository
        with open(os.path.join(self.apps_dir, "bell"), "w", encoding="ascii") as handle:
            handle.write(BELL)
        self.port = B.StopPort(broker=self.broker, token_file=os.path.join(self.apps_dir, "bell"))
        self.logged = []
        self.receiver.log = lambda **fields: self.logged.append(fields)
        self.now = time.time()
        self.receiver.github_states.clock = lambda: self.now
        for name in C.GITHUB_ENTRIES:
            self.root("DELETE", f"example-secrets/metadata/fleet/arc/generated/bromigos/{name}")

    def send(self, method, url, headers, body, timeout=15.0):
        if url.startswith(GITHUB_API + "/"):
            return self.hub(method, url, headers, body, timeout)
        if url.startswith("http://agent-broker.") and "/v1/github/" in url:
            status, doc = self.port.handle(method, urllib.parse.urlsplit(url).path, {"authorization": headers.get("Authorization")},
                                           "192.0.2.9", body)
            return status, json.dumps(doc).encode()
        return super().send(method, url, headers, body, timeout)

    # ---- the lab
    def read(self, name):
        status, raw = self.root("GET", f"example-secrets/data/fleet/arc/generated/bromigos/{name}")
        return json.loads(raw)["data"]["data"]["value"] if status == 200 else None

    def sync(self):
        """The lab's secret store copies the entries into the broker's files. An
        entry that's gone keeps its last copy (the store's default), the harder case."""
        os.makedirs(os.path.join(self.apps_dir, "bromigos"), exist_ok=True)
        for entry, name in zip(C.GITHUB_ENTRIES, ("github_app_id", "github_app_private_key", "github_app_installation_id")):
            value = self.read(entry)
            if value is not None:
                with open(os.path.join(self.apps_dir, "bromigos", name), "w", encoding="ascii") as handle:
                    handle.write(value)

    # ---- the browser
    def browser(self, url):
        parts = urllib.parse.urlsplit(url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}", LAN, "GitHub sends the browser back to the address the command used")
        answer = self.receiver.handle("GET", f"{parts.path}?{parts.query}", {}, "192.0.2.6", b"")
        return answer.status, answer.headers, b"".join(answer.chunks).decode("utf-8")

    def start(self):
        return self.post("/v1/connect/github/start", {"company": "bromigos", "check": False, "surface": "cli", "base": LAN})

    def create(self, doc):
        """Create GitHub App, then GitHub's first return trip: (the App's id, the install page)."""
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        code = self.hub.create(doc["manifest"], ORG)
        app_id = self.hub.next_app - 1
        status, headers, text = self.browser(doc["manifest"]["redirect_url"] + "?" + urllib.parse.urlencode({"code": code, "state": state}))
        self.assertEqual(status, 303, text)
        return app_id, headers["Location"]

    def install(self, app_id, install_url="", **kind):
        """Install, then GitHub's second return trip."""
        number = self.hub.install(app_id, ORG, **kind)
        status, _h, text = self.browser(self.hub.setup_return(app_id, number, install_url))
        return number, status, text

    def listing(self):
        status, doc, *_ = self.post("/v1/connect/github/reads", {"company": "bromigos"})
        self.assertEqual(status, 200, doc)
        return doc

    # ---- the runs
    def test_create_install_and_the_listing(self):
        status, doc, *_ = self.start()
        self.assertEqual((status, doc["status"]), (200, "started"), doc)
        app_id, install_url = self.create(doc)
        self.assertEqual((self.read("github-app-id"), self.read("github-app-installation")), (str(app_id), None))
        number, status, text = self.install(app_id, install_url)
        self.assertEqual(status, 200, text)
        self.assertEqual(self.read("github-app-installation"), str(number))
        self.sync()
        reads = self.listing()
        self.assertEqual((reads["listed"], reads["repositories"], reads["selection"]), (True, ["agents", "app"], "selected"))
        self.assertEqual((reads["control"], reads["control_work"], reads["to_tick"]), ("agents", True, ["app", "site", "agents"]))
        status, again, *_ = self.start()
        self.assertEqual(again["status"], "already")

    def test_resume_an_install_started_from_the_apps_own_page(self):
        """The owner's run: the install came back with no state of ours. The
        next run finds the installation itself and never offers Create."""
        status, doc, *_ = self.start()
        app_id, _install_url = self.create(doc)
        number, status, text = self.install(app_id, "", selection="all")     # from the App's page: no state
        self.assertEqual(status, 400)
        self.assertIn("the lab finds the installation on GitHub and keeps it", text)
        self.assertIn({"event": "github_callback", "step": "installed", "result": "refused", "reason": "state_unknown", "state_given": False,
                       "setup_action": "install"}, self.logged)
        self.sync()
        status, doc, *_ = self.start()
        self.assertEqual((status, doc["status"], doc["state"]), (200, "resumed", "done"), doc)
        self.assertNotIn("post_url", doc)
        self.assertEqual(self.read("github-app-installation"), str(number))
        self.sync()
        reads = self.listing()
        self.assertEqual((reads["selection"], sorted(reads["repositories"])), ("all", ["agents", "app", "old-experiment", "site"]))

    def test_resume_an_app_never_installed(self):
        status, doc, *_ = self.start()
        app_id, _install_url = self.create(doc)
        self.sync()
        status, doc, *_ = self.start()
        self.assertEqual(doc["status"], "install", doc)
        number, status, text = self.install(app_id, doc["install_url"])
        self.assertEqual(status, 200, text)
        self.assertEqual(self.read("github-app-installation"), str(number))

    def test_replace_an_app_deleted_on_github(self):
        """The owner's 08:35 run: the lab held the id and key of an App deleted on
        GitHub. Retired (on the real Vault, under the real policy) and made again
        in the same run, create-only."""
        status, doc, *_ = self.start()
        old, install_url = self.create(doc)
        self.install(old, install_url)
        self.sync()
        self.hub.delete(old)
        self.receiver.github_stored.clear()          # the pickup window long past
        status, doc, *_ = self.start()
        self.assertEqual((status, doc["status"], doc["retired"]), (200, "started", {"app_id": old, "why": "github_404"}), doc)
        self.assertEqual([self.read(n) for n in C.GITHUB_ENTRIES], [None, None, None], "every entry destroyed")
        new, install_url = self.create(doc)
        self.assertEqual(self.read("github-app-id"), str(new), "a create-only write works again after the retire")
        number, status, text = self.install(new, install_url)
        self.assertEqual(status, 200, text)
        self.sync()
        self.assertEqual(self.listing()["repositories"], ["agents", "app"])
        # The receiver still can't read one, nor retire anything else.
        status, _raw = C._http("GET", f"{VAULT}/v1/example-secrets/data/fleet/arc/generated/bromigos/github-app-key", {"X-Vault-Token": self.vault_token}, None)
        self.assertEqual(status, 403)
        for path in ("example-secrets/metadata/fleet/arc/generated/bromigos/session-key", "example-secrets/metadata/fleet/arc/google/bromigos",
                     "example-secrets/metadata/fleet/arc/generated/bromigos", "example-secrets/data/fleet/arc/generated/bromigos/github-app-id"):
            status, _raw = C._http("DELETE", f"{VAULT}/v1/{path}", {"X-Vault-Token": self.vault_token}, None)
            self.assertEqual(status, 403, path)
        self.assertEqual(self.read("github-app-id"), str(new))

    def test_a_failure_to_ask_github_retires_nothing(self):
        status, doc, *_ = self.start()
        old, install_url = self.create(doc)
        self.sync()
        self.receiver.github_stored.clear()
        for fault in (500, 502, 403, 429, "unreachable"):
            self.hub.fault = fault
            status, doc, *_ = self.start()
            self.assertEqual((status, doc["error"]["code"]), (503, "github_unchecked"), fault)
            self.assertEqual(self.read("github-app-id"), str(old), fault)

    def test_a_cut_copy_of_the_key_retires_nothing(self):
        """A half-synced or cut key file in the broker's copy: GitHub isn't
        asked, nothing is retired or started, and the reason is logged. The
        App stays alive and installed."""
        status, doc, *_ = self.start()
        app_id, install_url = self.create(doc)
        self.install(app_id, install_url)
        self.sync()
        path = os.path.join(self.apps_dir, "bromigos", "github_app_private_key")
        with open(path, encoding="ascii") as handle:
            text = handle.read()
        with open(path, "w", encoding="ascii") as handle:
            handle.write(text[:len(text) // 2])
        os.remove(os.path.join(self.apps_dir, "bromigos", "github_app_installation_id"))   # so the run gets past "already"
        self.receiver.github_stored.clear()
        before = len(self.hub.calls)
        status, doc, *_ = self.start()
        self.assertEqual((status, doc["error"]["code"]), (503, "app_unreadable"), doc)
        self.assertEqual(len(self.hub.calls), before, "GitHub isn't asked")
        self.assertEqual(self.read("github-app-id"), str(app_id), "nothing retired")
        self.assertIsNotNone(self.read("github-app-installation"))
        self.assertIn({"event": "github_start", "result": "app_unreadable", "company": "bromigos", "reason": "app_key"}, self.logged)

    def test_abandoned_after_the_retire_the_next_run_starts_clean(self):
        status, doc, *_ = self.start()
        old, _install_url = self.create(doc)
        self.sync()
        self.hub.delete(old)
        self.receiver.github_stored.clear()
        status, doc, *_ = self.start()
        self.assertEqual(doc["status"], "started")
        self.now += C.GITHUB_FLOW_SECONDS + 1               # the tab closed; the hour ran out
        self.sync()                                          # the broker's copy keeps the gone App
        status, doc, *_ = self.start()
        self.assertEqual((status, doc["status"]), (200, "started"), doc)
        new, install_url = self.create(doc)
        self.assertEqual(self.install(new, install_url)[1], 200)
        self.assertEqual(self.read("github-app-id"), str(new))

    def test_a_control_repository_that_is_not_a_work_repository(self):
        """EXAMPLECO's case: its project list doesn't include the control
        repository. All repositories covers it: the listing says so, and no
        shell gets a token for it."""
        self.broker.feeds = FeedsOf(["app", "site"])
        status, doc, *_ = self.start()
        app_id, install_url = self.create(doc)
        self.install(app_id, install_url, selection="all")
        self.sync()
        reads = self.listing()
        self.assertEqual((reads["selection"], reads["control_work"], reads["control_readable"], reads["to_tick"]),
                         ("all", False, True, ["app", "site"]))
        grant = E.EgressGrant("bromigos", "1", "1", "author", f"{ORG}/agents", 1, time.time() + 600)
        self.broker.egress.config = E.EgressConfig("http://egress-proxy:3129", 3600, {"contents": "read", "metadata": "read"}, {})
        self.assertEqual(self.broker.egress.token_for(grant, time.time()), ("", "control_repository"))
        grant = E.EgressGrant("bromigos", "1", "1", "author", f"{ORG}/app", 1, time.time() + 600)
        token, why = self.broker.egress.token_for(grant, time.time())
        self.assertEqual(why, "minted")


if __name__ == "__main__":
    unittest.main()
