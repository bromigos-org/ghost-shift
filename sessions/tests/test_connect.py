"""The connections receiver (sessions/connect.py; docs/connections.md,
"Connecting"): a founder connects the business's Google Workspace, the
refresh token goes straight into Vault, and nothing else may.

Google is a stand-in that refuses what Google's token endpoint refuses
(developers.google.com/identity/protocols/oauth2/web-server, read
2026-11-30): a code is one-time, short-lived, and bound to the client that
asked for it, its redirect and its PKCE challenge; a wrong one of any of
those is `invalid_grant` (a redirect that differs, `redirect_uri_mismatch`),
a wrong secret `invalid_client`.

Vault is real: a dev server (SESSIONS_TEST_VAULT_ADDR, its root token in
SESSIONS_TEST_VAULT_TOKEN; CI runs hashicorp/vault, the lab's version, as a
service). The receiver's token carries exactly the policy the lab-infra repo
applies (tests/connections-receiver.hcl, kept equal to the lab repository's ansible
role `vault`), so what it may and may not do is Vault's own answer, not this
test's. Without the variables those tests are skipped; CI sets them.
"""

from __future__ import annotations

import base64
import hashlib
import dataclasses
import html
import json
import re
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import connect as C  # noqa: E402
import outbound  # noqa: E402
from test_sessions import COFOUNDER, KEYS, MEMBER, OUTSIDER, OWNER, config  # noqa: E402

VAULT = os.environ.get("SESSIONS_TEST_VAULT_ADDR", "")
ROOT = os.environ.get("SESSIONS_TEST_VAULT_TOKEN", "")
POLICY = os.path.join(HERE, "connections-receiver.hcl")
WEB_ID = "123456789012-webwebwebwebwebweb.apps.googleusercontent.com"
WEB_SECRET = "GOCSPX-web-secret-abcdefgh"
DESKTOP_ID = "123456789012-deskdeskdeskdesk.apps.googleusercontent.com"
DESKTOP_SECRET = "GOCSPX-desk-secret-abcdefg"
TOKEN_URL = "https://google.test/token"
AUTH_URL = "https://google.test/auth"
PUBLIC = "https://sessions.lab.example"
LAN = "https://sessions-home.example"
GITHUB_API = "https://github.test/api"
GATEWAY_REMAINS = "the gateway key: made by the lab's key play (`ansible-playbook playbooks/services/litellm-keys.yml`)"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class FakeGoogle:
    """Google's authorization and token endpoints, as strict as Google's."""

    def __init__(self):
        self.clients = {WEB_ID: WEB_SECRET, DESKTOP_ID: DESKTOP_SECRET}
        self.codes = {}
        self.calls = 0

    def consent(self, url: str, email="agents@bromigos.example", hd="bromigos.example", scopes=None, limited=False, server_code=False) -> tuple:
        """The person signs in and allows: (the redirect's query, the code).
        `server_code`: an Android app's server code for the web client (no
        redirect, no challenge)."""
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)) if url else {}
        code = "4/0A" + secrets.token_urlsafe(30)
        self.codes[code] = {"client_id": q.get("client_id", WEB_ID), "redirect_uri": "" if server_code else q.get("redirect_uri"),
                            "challenge": None if server_code else q.get("code_challenge"), "expires": time.time() + 600,
                            "email": email, "hd": hd, "limited": limited,
                            # Google grants what the consent page asked for, unless the person left some unticked.
                            "scopes": scopes if scopes is not None else (tuple(q["scope"].split()) if q.get("scope") else C.GOOGLE_SCOPES)}
        return {"state": q.get("state"), "code": code, "scope": " ".join(C.GOOGLE_SCOPES)}, code

    def token(self, form: dict) -> tuple:
        self.calls += 1
        if form.get("grant_type") != "authorization_code" or "code" not in form:
            return 400, {"error": "invalid_request", "error_description": "Missing required parameter"}
        cid = form.get("client_id")
        if cid not in self.clients or (self.clients[cid] and form.get("client_secret") != self.clients[cid]):
            return 401, {"error": "invalid_client", "error_description": "Unauthorized"}
        grant = self.codes.pop(form["code"], None)        # one-time, whatever happens next
        if grant is None or grant["expires"] < time.time() or grant["client_id"] != cid:
            return 400, {"error": "invalid_grant", "error_description": "Bad Request"}
        if form.get("redirect_uri", "") != (grant["redirect_uri"] or ""):
            return 400, {"error": "redirect_uri_mismatch", "error_description": "Bad Request"}
        if grant["challenge"]:
            verifier = form.get("code_verifier") or ""
            if not verifier or b64(hashlib.sha256(verifier.encode()).digest()) != grant["challenge"]:
                return 400, {"error": "invalid_grant", "error_description": "Missing code verifier." if not verifier else "Invalid code verifier."}
        id_token = ".".join((b64(b'{"alg":"RS256"}'), b64(json.dumps({"email": grant["email"], "hd": grant["hd"]}).encode()), b64(b"sig")))
        answer = {"access_token": "ya29." + secrets.token_urlsafe(20), "expires_in": 3599, "refresh_token": "1//0g" + secrets.token_urlsafe(40),
                  "scope": " ".join(grant["scopes"]), "token_type": "Bearer", "id_token": id_token}
        if grant["limited"]:
            answer["refresh_token_expires_in"] = 604799
        return 200, answer


class FakeGitHubApps:
    """GitHub's `POST /app-manifests/{code}/conversions` (docs.github.com,
    "Create a GitHub App from a manifest", read 2026-12-01): no token, the
    code is the credential, it works once and for an hour, and the answer is
    201 with the new App's id, slug, name, owner, permissions, its private
    key (`pem`), its client secret and its webhook secret."""

    @staticmethod
    def pem(made: int) -> str:
        """The made-up private key of the `made`th App: a letter of its own, 64 times."""
        # Split, so the repository's own check for committed keys (tests/test_workflows.py) sees none here.
        label = "RSA PRIVATE" + " KEY"
        return f"-----BEGIN {label}-----\n" + chr(ord("A") + made) * 64 + f"\n-----END {label}-----\n"

    def __init__(self):
        self.codes, self.calls, self.made = {}, [], 0

    def created(self, manifest: dict, org: str, owner=None, permissions=None) -> str:
        """The owner pressed Create GitHub App: GitHub makes it and hands the browser a code."""
        self.made += 1
        code = "v1." + secrets.token_hex(20)
        self.codes[code] = {"id": 4000 + self.made, "slug": f"bromigos-lab-reader-{self.made}", "name": manifest["name"],
                            "owner": {"login": owner or org}, "permissions": permissions or manifest["default_permissions"],
                            "events": manifest["default_events"], "pem": self.pem(self.made),
                            "client_id": "Iv1.x", "client_secret": "cs_" + "c" * 30, "webhook_secret": "ws_" + "w" * 30,
                            "expires": time.time() + 3600}
        return code

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers)))
        m = re.fullmatch(re.escape(GITHUB_API) + r"/app-manifests/([^/]+)/conversions", url)
        if method != "POST" or m is None or "Authorization" in headers:
            return 404, b'{"message":"Not Found"}'
        app = self.codes.pop(urllib.parse.unquote(m.group(1)), None)
        if app is None or app["expires"] < time.time():
            return 404, b'{"message":"Not Found"}'
        return 201, json.dumps({k: v for k, v in app.items() if k != "expires"}).encode()


class VaultIsThere(unittest.TestCase):
    def test_ci_has_a_vault(self):
        """In CI the Vault tests must run: a skipped one would prove nothing."""
        if os.environ.get("SESSIONS_REQUIRE_VAULT"):
            self.assertTrue(VAULT and ROOT, "SESSIONS_REQUIRE_VAULT is set but no Vault is")


class Harness(unittest.TestCase):
    """A receiver for the stand-in Google, the store's configuration, and a
    Vault (the real dev server, or none)."""

    vault_token = ""
    app_client = "desktop"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = self.dir.name
        self.store = config(d)
        self.google = FakeGoogle()
        self.github_apps = FakeGitHubApps()
        self.listings, self.broker_listing = [], (503, b'{"error":"unavailable","reason":"no_app"}')
        self.helds, self.broker_held = [], (200, b'{"business":"bromigos","held":false,"calls":0}')
        self.recorded = []
        os.makedirs(os.path.join(d, "clients"))
        for name, value in (("web_client_id", WEB_ID), ("web_client_secret", WEB_SECRET), ("desktop_client_id", DESKTOP_ID),
                            ("desktop_client_secret", DESKTOP_SECRET)):
            with open(os.path.join(d, "clients", name), "w", encoding="ascii") as handle:
                handle.write(value)
        with open(os.path.join(d, "writer_connect"), "w", encoding="ascii") as handle:
            handle.write("c" * 40)
        with open(os.path.join(d, "bridge_token"), "w", encoding="ascii") as handle:
            handle.write("b" * 40)
        with open(os.path.join(d, "vault_token"), "w", encoding="ascii") as handle:
            handle.write(self.vault_token or "no-vault-in-this-test")
        self.settings = C.parse_settings(json.dumps(dict({
            "public_base": PUBLIC, "google_auth_url": AUTH_URL, "google_token_url": TOKEN_URL, "github_api_url": GITHUB_API,
            "vault": {"addr": VAULT or "http://127.0.0.1:9", "mount": "secret", "auth": {"token_file": os.path.join(d, "vault_token")}},
            "writer": {"url": "http://store.test:8091/v1/append", "token_file": os.path.join(d, "writer_connect")},
            "bridge": {"token_file": os.path.join(d, "bridge_token")},
            "businesses": {"bromigos": {"google": {"vault_path": "fleet/google/bromigos", "clients_path": "fleet/connect/bromigos/google-clients",
                                                   "clients_dir": os.path.join(d, "clients"), "domain": "bromigos.example",
                                                   "app_client": self.app_client},
                                        "tools": {"admin": True, "connections": {"funnel": "client", "studio": "token", "notify_slack": "token",
                                                                                 "model_key": "token"},
                                                  "stop": True, "uses": {"model_key": "the gateway's paid routes, once their switch is on"}},
                                        "generated": [{"name": "session-key", "kind": "hex32"}, {"name": "webhook_secret", "kind": "hex32"}],
                                        "remains": [GATEWAY_REMAINS],
                                        "github": {"org": "bromigos-example", "site": "https://bromigos.example"}}}}, **self.more_settings(d))),
                                         self.store)
        jwks = S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30)
        self.receiver = C.Receiver(self.settings, jwks, C.Vault(self.settings, send=self.send), send=self.send, log=lambda **f: None)

    def more_settings(self, d: str) -> dict:
        """Top-level settings a test class adds (the stop bell, for GitHub's listing)."""
        return {}

    def send(self, method, url, headers, body, timeout=15.0):
        if url == TOKEN_URL:
            status, doc = self.google.token(dict(urllib.parse.parse_qsl(body.decode("ascii"))))
            return status, json.dumps(doc).encode()
        if url.startswith(GITHUB_API + "/"):
            return self.github_apps(method, url, headers, body)
        if url.startswith("http://agent-broker.") and url.endswith("/v1/github/held"):
            self.helds.append((url, headers.get("Authorization"), json.loads(body)))
            return self.broker_held
        if url.startswith("http://agent-broker.") and url.endswith("/v1/github/app"):
            self.listings.append((url, headers.get("Authorization"), json.loads(body)))
            return self.broker_listing
        if url.startswith("http://store.test"):
            self.recorded.append((headers, json.loads(body)))
            return 200, json.dumps({"receipts": [{"status": "appended"}]}).encode()
        return C._http(method, url, headers, body, timeout)

    def post(self, path, body, token=None, bridge=False):
        token = ("b" * 40) if bridge else (token or KEYS.token(scp=('openid', 'lab:read', 'ghosts:answer')))
        return self.receiver.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.5", json.dumps(body).encode())

    def get(self, path, token=None):
        headers = {"authorization": f"Bearer {token or KEYS.token(scp=('openid', 'lab:read', 'ghosts:answer'))}"}
        return self.receiver.handle("GET", path, headers, "192.0.2.5", b"")

    def start(self, customer=None, **more):
        status, doc, *_ = self.post("/v1/connect/google/start", dict({"company": "bromigos", "customer_data": customer or {"none": True},
                                                                      "surface": "board"}, **more))
        self.assertEqual(status, 200, doc)
        return doc

    def callback(self, query: dict):
        answer = self.receiver.handle("GET", f"{C.CALLBACK_PATH}?{urllib.parse.urlencode(query)}", {}, "192.0.2.6", b"")
        self.assertIsInstance(answer, S.Download)
        return answer.status, html.unescape(b"".join(answer.chunks).decode("utf-8"))


class Rules(Harness):
    """Who may, what is asked, and what Google's answers mean: no Vault needed
    (these never reach the write)."""

    def test_only_a_founder_with_the_owners_scope(self):
        body = {"company": "bromigos", "customer_data": {"none": True}}
        self.assertEqual(self.post("/v1/connect/google/start", body, KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertEqual(self.post("/v1/connect/google/start", body, KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.post("/v1/connect/google/start", body, KEYS.token(scp=("lab:read",)))[0], 403, "a reading token never connects")
        self.assertEqual(self.receiver.handle("POST", "/v1/connect/google/start", {}, "x", b'{"company": "bromigos"}')[0], 401)
        self.assertEqual(self.post("/v1/connect/google/start", body, KEYS.token(sub=COFOUNDER, scp=("lab:read", "ghosts:answer")))[0], 200,
                         "a co-founder needs no Vault of their own")

    def test_ready_says_whether_the_clients_are_there_and_nothing_of_them(self):
        status, doc, *_ = self.get("/v1/connect/google/ready?company=bromigos")
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["company"], doc["web"], doc["desktop"]), ("bromigos", True, True))
        text = json.dumps(doc)
        for secret in (WEB_ID, WEB_SECRET, DESKTOP_ID, DESKTOP_SECRET, WEB_SECRET[-4:], DESKTOP_SECRET[-4:]):
            self.assertNotIn(secret, text)
        os.remove(os.path.join(self.settings.google["bromigos"].clients_dir, "desktop_client_secret"))
        status, doc, *_ = self.get("/v1/connect/google/ready?company=bromigos")
        self.assertEqual((status, doc["web"], doc["desktop"]), (200, True, False))
        self.assertIn("desktop client", doc["words"])
        for name in ("web_client_id", "web_client_secret"):
            os.remove(os.path.join(self.settings.google["bromigos"].clients_dir, name))
        status, doc, *_ = self.get("/v1/connect/google/ready?company=bromigos")
        self.assertEqual((status, doc["web"], doc["desktop"]), (200, False, False))
        self.assertIn("web and desktop clients", doc["words"])

    def test_ready_is_a_founders_question(self):
        path = "/v1/connect/google/ready?company=bromigos"
        self.assertEqual(self.get(path, KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertEqual(self.get(path, KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.get(path, KEYS.token(scp=("lab:read",)))[0], 403)
        self.assertEqual(self.receiver.handle("GET", path, {}, "x", b"")[0], 401)
        for bad in ("", "?company=", "?company=Not_A_Slug", "?company=bromigos&x=1"):
            self.assertEqual(self.get("/v1/connect/google/ready" + bad)[0], 400, bad)
        self.assertEqual(self.post("/v1/connect/google/ready", {"company": "bromigos"})[0], 404, "a GET only")

    def test_no_sign_in_without_the_customer_data_answer(self):
        for missing in (None, {}, {"folders": []}, {"other": ["x"]}, {"folders": ["../../etc"]}):
            status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": missing})
            self.assertEqual(status, 400, missing)
            self.assertIn("customers' material", doc["error"]["message"])
        doc = self.start({"folders": ["1AbCdEf"], "calendars": ["c_123@group.calendar.google.com"]})
        self.assertTrue(doc["auth_url"].startswith(AUTH_URL))

    def test_the_consent_url(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.start()["auth_url"]).query))
        self.assertEqual((q["client_id"], q["redirect_uri"], q["code_challenge_method"], q["access_type"], q["prompt"], q["hd"]),
                         (WEB_ID, PUBLIC + C.CALLBACK_PATH, "S256", "offline", "consent", "bromigos.example"))
        self.assertEqual(q["scope"].split(), list(C.GOOGLE_SCOPES))
        self.assertNotIn(WEB_SECRET, json.dumps(q))

    def test_a_state_the_lab_did_not_start_or_one_used_twice(self):
        status, text = self.callback({"state": "x" * 43, "code": "4/0Afake-code-123"})
        self.assertEqual(status, 400)
        self.assertIn("isn't one the lab started", text)

    def test_the_bridge_door_is_the_same_state_machine(self):
        """The phone's Connect through the bridge: the bridge's token and who;
        a loopback redirect with the business's app client; the state bound
        to the founder and the device; nothing secret in the answer."""
        who = {"sub": "uid-owner-0001", "matrix_user": "@nick:brodec.example", "device_id": "PHONE1"}
        status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "kind": "google", "customer_data": {"none": True},
                                                                 "redirect": "loopback", "who": who}, bridge=True)
        self.assertEqual(status, 200, doc)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["auth_url"]).query))
        self.assertEqual((q["client_id"], q["redirect_uri"]), (DESKTOP_ID, f"http://127.0.0.1:{doc['redirect_port']}/callback"))
        self.assertTrue(49152 <= doc["redirect_port"] <= 65535)
        self.assertNotIn(DESKTOP_SECRET, json.dumps(doc))
        _q, code = self.google.consent(doc["auth_url"])
        other = dict(who, device_id="LAPTOP2")
        status, refused, *_ = self.post("/v1/connect/google/finish", {"state": doc["state"], "code": code, "who": other}, bridge=True)
        self.assertEqual((status, refused["error"]["code"]), (400, "state_unknown"), "another device")
        status, refused, *_ = self.post("/v1/connect/google/finish", {"state": doc["state"], "code": code, "who": who}, token="b" * 39 + "x")
        self.assertEqual(status, 401)
        member = dict(who, sub="uid-member-0005")
        self.assertEqual(self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": {"none": True}, "who": member}, bridge=True)[0], 403)
        self.assertEqual(self.post("/v1/connect/google/start", {"company": "bromigos", "who": who}, bridge=True)[1]["error"]["code"],
                         "customer_data_needed")
        self.assertEqual(self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": {"none": True}, "redirect": "web",
                                                                "who": who}, bridge=True)[0], 400, "an app's sign-in is never the web door's")

    def test_cancel_is_a_plain_refusal(self):
        doc = self.start()
        query, _code = self.google.consent(doc["auth_url"])
        status, text = self.callback({"state": query["state"], "error": "access_denied"})
        self.assertEqual(status, 400)
        self.assertIn("You chose not to allow access", text)
        flow = self.get(f"/v1/connect/flows/{doc['flow']}")[1]
        self.assertEqual(flow["state"], "refused")

    def test_googles_refusals_in_words(self):
        doc = self.start()
        query, code = self.google.consent(doc["auth_url"])
        self.google.clients[WEB_ID] = "rotated-secret-0000000000"
        status, text = self.callback({"state": query["state"], "code": code})
        self.assertEqual(status, 400)
        self.assertIn("didn't recognise the business's sign-in client", text)

    def test_a_flow_is_its_founders_alone(self):
        doc = self.start()
        self.assertEqual(self.get(f"/v1/connect/flows/{doc['flow']}", KEYS.token(sub=COFOUNDER, scp=("lab:read", "ghosts:answer")))[0], 404)

    def test_a_named_account_is_asked_again_and_says_so(self):
        """docs/google.md, "Several accounts": a further account has a name, its
        own customer-material answer, and the plain line about a personal
        account; `use` and `replace` are the founder's."""
        doc = self.start({"folders": ["1Own"]}, connection="nick", use="meeting")
        self.assertEqual(doc["connection"], "google.nick")
        self.assertIn("more than company material", doc["words"])
        self.assertIn("customer-material question again", doc["words"])
        self.assertEqual(self.start()["connection"], "google")
        self.assertNotIn("more than company material", self.start(connection="default")["words"])
        for bad in ({"connection": "Nick"}, {"connection": "nick/other"}, {"connection": "x" * 32}, {"connection": "nick", "use": "everyone"},
                    {"use": "meeting"}, {"connection": "nick", "replace": "yes"}):
            status, _doc, *_ = self.post("/v1/connect/google/start", dict({"company": "bromigos", "customer_data": {"none": True}}, **bad))
            self.assertEqual(status, 400, bad)
        status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "connection": "nick"})
        self.assertEqual((status, doc["error"]["code"]), (400, "customer_data_needed"), "the question again, for this account")
        status, doc, *_ = self.post("/v1/connect/google/remove", {"company": "bromigos"})
        self.assertEqual(status, 400, "the default account is disconnected, not removed")
        status, _doc, *_ = self.post("/v1/connect/google/remove", {"company": "bromigos", "connection": "nick"},
                                     KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))
        self.assertEqual(status, 403, "a founder only")


class Mail(Harness):
    """Mail as an opt-in on the sign-in (docs/google.md, "Mail"): no Vault
    needed, these never reach the write (WithVault has the whole sign-in)."""

    MARKING = {"none": True, "mail": {"domains": ["Customer.example"], "addresses": [], "labels": ["Customers/Acme"]}}

    def scopes(self, doc) -> list:
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["auth_url"]).query))["scope"].split()

    def test_without_mail_the_consent_and_the_check_are_as_before(self):
        """Byte for byte: a company that does not opt in is never asked for Gmail."""
        self.assertEqual(C.GOOGLE_SCOPES, ("openid", "email", "https://www.googleapis.com/auth/calendar", "https://www.googleapis.com/auth/drive",
                                           "https://www.googleapis.com/auth/meetings.space.readonly",
                                           "https://www.googleapis.com/auth/meetings.space.created"))
        for body in ({}, {"mail": False}):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.start(**body)["auth_url"]).query))
            self.assertEqual(q["scope"], "openid email https://www.googleapis.com/auth/calendar https://www.googleapis.com/auth/drive "
                                         "https://www.googleapis.com/auth/meetings.space.readonly https://www.googleapis.com/auth/meetings.space.created")
        base = {"refresh_token": "1//0g" + "r" * 40, "scope": " ".join(C.GOOGLE_SCOPES),
                "id_token": ".".join((b64(b"{}"), b64(json.dumps({"email": "agents@bromigos.example", "hd": "bromigos.example"}).encode()), b64(b"s")))}
        self.assertEqual(C.check_answer(base, "bromigos.example"), (base["refresh_token"], "agents@bromigos.example"))
        with self.assertRaises(C.Refused) as caught:
            C.check_answer(dict(base, scope="openid email https://www.googleapis.com/auth/calendar"), "bromigos.example")
        self.assertEqual(caught.exception.words, "Not every permission was allowed (drive, meetings.space.readonly, meetings.space.created): connect again and tick every box.")

    def test_with_mail_two_more_and_both_must_be_granted(self):
        doc = self.start(self.MARKING, mail=True)
        self.assertEqual(self.scopes(doc), list(C.GOOGLE_SCOPES) + ["https://www.googleapis.com/auth/gmail.modify",
                                                                    "https://www.googleapis.com/auth/gmail.settings.basic"])
        self.assertIn("Gmail refuses permanent deletion", doc["words"])
        answer = {"refresh_token": "1//0g" + "r" * 40, "scope": " ".join(C.GOOGLE_SCOPES) + " https://www.googleapis.com/auth/gmail.modify",
                  "id_token": ".".join((b64(b"{}"), b64(json.dumps({"email": "nick@bromigos.example", "hd": "bromigos.example"}).encode()), b64(b"s")))}
        with self.assertRaises(C.Refused) as caught:
            C.check_answer(answer, "bromigos.example", mail=True)
        self.assertEqual((caught.exception.word, caught.exception.words),
                         ("scopes_missing", "Not every permission was allowed (gmail.settings.basic): connect again and tick every box."))
        answer["scope"] += " https://www.googleapis.com/auth/gmail.settings.basic"
        self.assertEqual(C.check_answer(answer, "bromigos.example", mail=True)[1], "nick@bromigos.example")

    def test_a_personal_account_by_its_exact_address(self):
        """Mail slice 10: a consumer account has no Workspace domain, so the
        sign-in takes the exact addresses `google.accounts` names, verified
        by Google, and no other."""
        def answer(email, verified=True, hosted=""):
            claims = {"email": email, "email_verified": verified, **({"hd": hosted} if hosted else {})}
            return {"refresh_token": "1//0g" + "r" * 40, "scope": " ".join(C.GOOGLE_SCOPES),
                    "id_token": ".".join((b64(b"{}"), b64(json.dumps(claims).encode()), b64(b"s")))}
        mine = ("pat.personal@example.com",)
        self.assertEqual(C.check_answer(answer("Pat.Personal@example.com"), "", accounts=mine)[1], "pat.personal@example.com")
        for wrong in (answer("someone.else@example.com"), answer("pat.personal@example.com", verified=False), answer("agents@bromigos.example", hosted="bromigos.example")):
            with self.assertRaises(C.Refused) as caught:
                C.check_answer(wrong, "", accounts=mine)
            self.assertEqual(caught.exception.word, "wrong_account")
        with self.assertRaises(C.Refused):
            C.check_answer(answer("pat.personal@example.com"), "", accounts=())
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(C.consent_url(self.settings, "id", "r", "c", "s", "", accounts=mine)).query))
        self.assertEqual((q.get("hd"), q["login_hint"]), (None, "pat.personal@example.com"))
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(C.consent_url(self.settings, "id", "r", "c", "s", "bromigos.example")).query))
        self.assertEqual((q["hd"], q.get("login_hint")), ("bromigos.example", None), "a Workspace business as before")

    def test_a_personal_sites_settings(self):
        google = {"vault_path": "fleet/google/bromigos", "clients_path": "fleet/connect/bromigos/google-clients", "clients_dir": "/tmp/x",
                  "accounts": ["pat.personal@example.com"]}
        base = {"public_base": PUBLIC, "google_auth_url": AUTH_URL, "google_token_url": TOKEN_URL, "github_api_url": GITHUB_API,
                "vault": {"addr": "http://127.0.0.1:9", "mount": "secret", "auth": {"token_file": "/tmp/none"}},
                "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/tmp/none"}}
        site = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"google": google}})), self.store).google["bromigos"]
        self.assertEqual((site.domain, site.accounts), ("", ("pat.personal@example.com",)))
        for bad in (dict(google, accounts=["Pat@Example.com"]), dict(google, accounts=[]), dict(google, domain="x.example")):
            with self.assertRaises(S.ConfigError, msg=bad):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"google": bad}})), self.store)

    def test_the_full_mail_scope_can_never_be_asked(self):
        self.assertEqual(C.NEVER_SCOPES, ("https://mail.google.com/",))
        for mail in (False, True):
            self.assertNotIn("https://mail.google.com/", C.google_scopes(mail))
        doc = self.start(self.MARKING, mail=True)
        self.assertNotIn("mail.google.com", urllib.parse.unquote(doc["auth_url"]))
        saved = C.GOOGLE_MAIL_SCOPES
        C.GOOGLE_MAIL_SCOPES = saved + ("https://mail.google.com/",)
        try:
            with self.assertRaises(AssertionError):
                C.google_scopes(True)
        finally:
            C.GOOGLE_MAIL_SCOPES = saved

    def test_with_mail_whose_mail_is_customers_is_asked(self):
        for customer in ({"none": True}, {"folders": ["1Customers"]}, {"none": True, "mail": {"senders": []}},
                         {"none": True, "mail": {"domains": "customer.example"}}, {"none": True, "mail": {"addresses": ["not an address"]}},
                         {"none": True, "mail": ["customer.example"]}, {"none": True, "mail": {"labels": [" padded"]}},
                         {"none": True, "mail": {"domains": ["x"] * 51}}):
            status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": customer, "mail": True})
            self.assertEqual((status, doc["error"]["code"]), (400, "customer_mail_needed"), customer)
            self.assertIn("mail is customers' material", doc["error"]["message"])
        status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": {"none": True}, "mail": "yes"})
        self.assertEqual((status, doc["error"]["code"]), (400, "bad_request"))
        self.assertEqual(C.customer_marking(self.MARKING, True),
                         {"none": True, "mail": {"addresses": [], "domains": ["customer.example"], "labels": ["Customers/Acme"]}})
        self.assertEqual(C.customer_marking({"folders": ["1Customers", "1Customers"]}), {"folders": ["1Customers"]}, "as before without mail")
        self.assertEqual(C.customer_marking({"none": True}), {"none": True})


class RowsTheBrokerReports(Harness):
    """Every row the receiver names for a founder to wait on is a row the
    broker reports, in a report built from the same settings: the admin
    system's connections and the notice channels from the broker's own code
    (broker/connections.py `catalogue`, broker/notify.py), each credential where
    the lab's copy of the receiver's entry lands. On 2026-12-01 the owner's
    `bromigos connect token --name notify_slack` waited on `tool.notify_slack`,
    which the broker never reports (it says `notify.notify_slack`), until it
    timed out."""

    def broker_rows(self, admin_dir: str) -> dict:
        sys.path.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
        import admin as broker_admin  # noqa: E402  (the broker's own code)
        import connections as broker_connections  # noqa: E402
        import notify as broker_notify  # noqa: E402
        import credentials as broker_credentials  # noqa: E402
        tools = self.settings.tools["bromigos"]
        channels = [n for n in tools.connections if outbound.CHANNEL_RE.fullmatch(n)]
        site = {"token_url": "https://admin.test/token", "mcp_url": "https://admin.test/mcp", "auth": "basic", "scopes": ["x.view"],
                "queries": [{"name": "rules", "tool": "list_rules", "arguments": {}, "any_job": True,
                             "shape": {"keys": ["rules", "count"], "dimensions": {}, "max_items": 50}}],
                "connections": {n: ({"scopes": ["x.view"]} if kind == "client" else {"auth": "token", "scopes": ["x.view"]})
                                for n, kind in tools.connections.items() if n not in channels}}
        desk = broker_admin.AdminDesk(broker_admin.parse_admin_config(json.dumps({"businesses": {"bromigos": site}}), {"bromigos"}), admin_dir)
        sink = broker_notify.NotifySink(broker_notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": channels}}}), {"bromigos"}),
                                        admin_dir, "", lambda: None, log=lambda **f: None)

        class Broker:
            admin, notify, google, plane, egress, acts = desk, sink, None, None, None, None
            book = broker_credentials.CredentialBook(time.time)

            @staticmethod
            def clock():
                return time.time()

            @staticmethod
            def credentials(_business):
                return []

        return {row["id"]: row for row in broker_connections.catalogue(Broker, "bromigos")}

    def test_the_rule_is_the_brokers(self):
        sys.path.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
        import notify as broker_notify  # noqa: E402
        self.assertEqual(outbound.CHANNEL_RE.pattern, broker_notify._NAME_RE.pattern, "one rule: the broker's, shared by the store and the receiver")
        self.assertIs(S._CHANNEL_RE, outbound.CHANNEL_RE)

    def test_a_connection_no_broker_reports_says_what_uses_it_and_is_not_waited_for(self):
        """2026-12-16: `bromigos connect token --name gemini_api` waited past its limit for a row
        nothing reports (the model gateway reads the key, and its switch was off). A connection
        the settings give `uses` is answered `wait: false` with those words, and recorded `stored`,
        so the store shows it "stored, not in use yet" (connection_feed.py)."""
        written = []
        original = C.Vault.put
        C.Vault.put = lambda self_, path, data: written.append((path, sorted(data)))
        try:
            status, doc, *_ = self.post("/v1/connect/tools/store", {"company": "bromigos", "connection": "model_key", "token": "AIza" + "x" * 35})
            change = self.recorded[-1][1]["events"][0]["payload"]
            # Any other connection is as before: recorded connected, and waited for.
            other, odoc, *_ = self.post("/v1/connect/tools/store", {"company": "bromigos", "connection": "studio", "token": "pat_" + "x" * 30})
            other_action = self.recorded[-1][1]["events"][0]["payload"]["action"]
        finally:
            C.Vault.put = original
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["row"], doc["wait"], doc["uses"]), ("tool.model_key", False, "the gateway's paid routes, once their switch is on"))
        self.assertEqual(doc["words"], "Stored the model_key connection. What uses it: the gateway's paid routes, once their switch is on.")
        self.assertEqual(written[0], ("fleet/admin/bromigos-model_key", ["token"]))
        self.assertEqual((change["connection"], change["action"]), ("tool.model_key", "stored"))
        self.assertNotIn("x" * 35, json.dumps([doc, self.recorded]))
        self.assertEqual((other, "wait" in odoc, other_action), (200, False, "connected"))

    def test_every_stored_connection_names_a_row_the_broker_reports(self):
        admin_dir = os.path.join(self.dir.name, "admin")
        written = []
        original = C.Vault.put
        C.Vault.put = lambda self_, path, data: written.append((path, data))
        try:
            answers = {}
            hook = "https://hooks.slack.com/services/T0/B0/" + "x" * 24
            for name, body in (("notify_slack", {"token": hook}), ("studio", {"token": "pat_" + "x" * 30}),
                               ("funnel", {"client_id": "funnel-client", "client_secret": "s" * 24}),
                               ("", {"client_id": "admin-client", "client_secret": "a" * 24})):
                status, doc, *_ = self.post("/v1/connect/tools/store", dict({"company": "bromigos", "connection": name}, **body))
                self.assertEqual(status, 200, doc)
                answers[name] = doc["row"]
            status, doc, *_ = self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True})
            self.assertEqual(status, 200, doc)
            answers["stop"] = doc["row"]
        finally:
            C.Vault.put = original
        self.assertEqual(answers, {"notify_slack": "notify.notify_slack", "studio": "tool.studio", "funnel": "tool.funnel", "": "admin", "stop": "switches"})
        # The lab's secret store copies each entry beside the broker
        # (fleet/admin/<b>-<name> -> <admin dir>/<b>@<name>/<field>).
        for path, data in written:
            entry = path.rsplit("/", 1)[1]
            folder = entry.replace("bromigos-", "bromigos@", 1) if "-" in entry else entry
            os.makedirs(os.path.join(admin_dir, folder), exist_ok=True)
            for field, value in data.items():
                with open(os.path.join(admin_dir, folder, field), "w", encoding="ascii") as handle:
                    handle.write(value)
        rows = self.broker_rows(admin_dir)
        for name, row in answers.items():
            self.assertIn(row, rows, f"{name or 'admin'}: the receiver names {row}, the broker reports {sorted(rows)}")
        self.assertEqual(rows["notify.notify_slack"]["state"], "connected")
        self.assertEqual((rows["tool.studio"]["state"], rows["tool.funnel"]["state"]), ("connected", "connected"))
        # Google: the default account's row and a further account's are named alike on both sides.
        self.assertIn(C.connection_id(""), rows)
        self.assertEqual(C.connection_id("nick"), "google.nick")


class NoticeTest(Harness):
    """A founder's test message on a notice channel (docs/connections.md, "A
    test message"): asked of the store's writers' port with the receiver's
    connect token, waited for, and answered in plain words for each reason."""

    def setUp(self):
        super().setUp()
        self.receiver.sleep = lambda _s: None
        self.states = []          # what the stand-in store answers for the test, in turn
        self.asked = []
        self.store_status = 202

    def send(self, method, url, headers, body, timeout=15.0):
        if url.startswith("http://store.test") and "/v1/notify/test" in url:
            self.asked.append((method, url, headers, json.loads(body) if body else None))
            if method == "POST":
                return self.store_status, json.dumps({"schema": 1, "status": "queued", "test_id": 7, "channel": "notify_slack"}).encode()
            if url.endswith("/v1/notify/test/99"):
                return 404, json.dumps({"error": {"code": "not_found"}}).encode()
            doc = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return 200, json.dumps(dict({"schema": 1, "test_id": 7, "channel": "notify_slack", "took": None, "why": None, "channel_state": "unknown",
                                         "failures": 0, "asked_at": "2026-12-02T05:00:00Z"}, **doc)).encode()
        return super().send(method, url, headers, body, timeout)

    def ask(self, token=None, **body):
        return self.post("/v1/connect/notify/test", dict({"company": "bromigos", "channel": "notify_slack"}, **body), token)[:2]

    def test_only_a_founder_and_only_a_named_channel(self):
        self.states = [{"state": "sent", "took": True}]
        self.assertEqual(self.ask(KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertEqual(self.ask(KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.ask(KEYS.token(scp=("lab:read",)))[0], 403)
        self.assertEqual(self.ask(channel="slack")[0], 400)
        status, doc = self.ask(channel="notify_discord")
        self.assertEqual((status, doc["error"]["code"]), (404, "unknown_connection"))
        self.assertIn("notify_slack", doc["error"]["message"])
        self.assertEqual(self.asked, [], "nothing reached the store")

    def test_it_goes_through_the_store_and_says_it_got_there(self):
        self.states = [{"state": "queued"}, {"state": "taken"}, {"state": "sent", "took": True, "channel_state": "delivering"}]
        status, doc = self.ask()
        self.assertEqual(status, 200, doc)
        self.assertEqual({k: doc[k] for k in ("state", "took", "why", "test_id", "channel")},
                         {"state": "sent", "took": True, "why": None, "test_id": 7, "channel": "notify_slack"})
        self.assertEqual(doc["words"], 'The test reached notify_slack: look for "Test from your lab" in that Slack channel.')
        self.assertNotIn("poll", doc)
        method, url, headers, body = self.asked[0]
        self.assertEqual((method, url, body), ("POST", "http://store.test:8091/v1/notify/test", {"channel": "notify_slack", "by": "uid-owner-0001"}))
        self.assertEqual((headers["Session-Tenant"], headers["Authorization"]), ("bromigos", "Bearer " + "c" * 40))
        self.assertEqual([a[1] for a in self.asked[1:]], ["http://store.test:8091/v1/notify/test/7"] * 3)

    def test_every_reason_in_plain_words(self):
        for why, words in (("http_404", "Slack refused the webhook (http_404): it was deleted or its address is wrong."),
                           ("no_webhook_stored", "No webhook is stored for notify_slack: bromigos connect token --company bromigos --name notify_slack"),
                           ("not_a_webhook", "What is stored for notify_slack is not a webhook address: make an incoming webhook in Slack, then store "
                                             "its address: bromigos connect token --company bromigos --name notify_slack"),
                           ("not_yet_in_broker", "The webhook for notify_slack is stored, but the lab's broker doesn't have it yet"),
                           ("not_configured", "The lab's settings don't send this company's notices to notify_slack"),
                           ("broker_not_taking", "The lab's broker isn't taking messages"),
                           ("rate_limited", "Slack asked the lab to slow down"),
                           ("unreachable", "The lab couldn't reach Slack.")):
            self.asked = []
            self.states = [{"state": "queued" if why == "broker_not_taking" else "failed", "took": None if why == "broker_not_taking" else False,
                            "why": why}]
            status, doc = self.ask()
            self.assertEqual((status, doc["why"]), (200, why))
            self.assertTrue(doc["words"].startswith(words), (why, doc["words"]))
        self.states = [{"state": "failed", "took": False, "why": "http_404", "channel_state": "not_delivering", "failures": 4}]
        self.assertTrue(self.ask()[1]["words"].endswith("The channel is marked not delivering: its last 4 messages failed."))

    def test_still_on_its_way_and_asked_again(self):
        self.states = [{"state": "queued"}]
        status, doc = self.ask()
        self.assertEqual((status, doc["state"], doc["took"]), (200, "queued", None))
        self.assertEqual(doc["poll"], {"path": "/v1/connect/notify/test/result", "body": {"company": "bromigos", "test_id": 7}})
        self.assertEqual(len(self.asked), 2 + int(C.TEST_WAIT_SECONDS / C.TEST_POLL_SECONDS), "waited about ten seconds, then answered")
        self.states = [{"state": "sent", "took": True}]
        status, doc = self.post("/v1/connect/notify/test/result", {"company": "bromigos", "test_id": 7})[:2]
        self.assertEqual((status, doc["state"]), (200, "sent"))
        self.assertEqual(self.post("/v1/connect/notify/test/result", {"company": "bromigos", "test_id": 99})[0], 404)
        self.assertEqual(self.post("/v1/connect/notify/test/result", {"company": "bromigos", "test_id": "7"})[0], 400)
        self.assertEqual(self.post("/v1/connect/notify/test/result", {"company": "bromigos", "test_id": 7},
                                   KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)

    def test_a_store_from_before_the_test(self):
        self.store_status = 404
        status, doc = self.ask()
        self.assertEqual((status, doc["error"]["code"]), (502, "store_too_old"))


class ToolRules(Harness):
    """The business's own tools and the stop: who may, and what is refused
    before anything reaches Vault."""

    STUDIO = {"company": "bromigos", "connection": "studio", "token": "pat_" + "x" * 30, "project_id": "proj_drafts-1", "surface": "cli"}

    def test_only_a_founder(self):
        member = KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer"))
        self.assertEqual(self.post("/v1/connect/tools/store", self.STUDIO, member)[0], 403)
        self.assertEqual(self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True}, member)[0], 403)
        self.assertEqual(self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True},
                                   KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True}, KEYS.token(scp=("lab:read",)))[0], 403)

    def test_only_what_the_settings_name(self):
        status, doc, *_ = self.post("/v1/connect/tools/store", dict(self.STUDIO, connection="social"))
        self.assertEqual((status, doc["error"]["code"]), (404, "unknown_connection"))
        self.assertIn("funnel, model_key, notify_slack, studio", doc["error"]["message"])

    def test_a_name_with_an_underscore_is_written_to_its_own_entry(self):
        """notify_slack (agents broker/notify.py): its entry is
        fleet/admin/<business>-notify_slack. Until 2026-12-01 the path
        rule refused an underscore, so it was never stored (vault_refused)."""
        written = []
        original = C.Vault.put
        C.Vault.put = lambda self_, path, data: written.append((path, sorted(data)))
        try:
            status, doc, *_ = self.post("/v1/connect/tools/store", {"company": "bromigos", "connection": "notify_slack",
                                                                    "token": "https://hooks.slack.com/services/T0/B0/" + "x" * 24})
        finally:
            C.Vault.put = original
        self.assertEqual((status, doc["row"]), (200, "notify.notify_slack"), doc)
        self.assertEqual(written, [("fleet/admin/bromigos-notify_slack", ["token"])])
        vault = C.Vault(self.receiver.settings)
        # The rule is of what follows the receiver's prefix, and a path outside the prefix is no path at all.
        self.assertTrue(C._PATH_RE.fullmatch(vault.below("fleet/admin/bromigos-notify_slack")))
        for bad in ("fleet/admin/../x", "fleet/Admin/x", "fleet/admin/a b", "lab-infra/arc_x/admin/y"):
            self.assertIsNone(C._PATH_RE.fullmatch(vault.below(bad) or ""), bad)
        status, doc, *_ = self.post("/v1/connect/tools/store", dict(self.STUDIO, connection="../google"))
        self.assertEqual(status, 404)

    def test_the_right_kind_of_credential(self):
        client = {"company": "bromigos", "connection": "funnel", "client_id": "funnel-client", "client_secret": "s" * 24}
        self.assertEqual(self.post("/v1/connect/tools/store", dict(client, token="pat_" + "x" * 30))[0], 400, "a client, not a token")
        self.assertEqual(self.post("/v1/connect/tools/store", dict(client, client_secret="short"))[0], 400)
        self.assertEqual(self.post("/v1/connect/tools/store", dict(client, client_secret="has a space in it"))[0], 400)
        self.assertEqual(self.post("/v1/connect/tools/store", {k: v for k, v in self.STUDIO.items() if k != "token"})[0], 400)
        self.assertEqual(self.post("/v1/connect/tools/store", dict(self.STUDIO, client_id="x"))[0], 400, "a token, not a client")
        self.assertEqual(self.post("/v1/connect/tools/store", dict(self.STUDIO, project_id="../../x"))[0], 400)
        self.assertEqual(self.post("/v1/connect/tools/store", dict(self.STUDIO, extra=1))[0], 400)
        self.assertEqual(self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": "yes"})[0], 400)

    def test_a_business_without_tools_settings(self):
        settings = json.loads(json.dumps({"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "auth": {"token_file": "/dev/null"}},
                                          "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/dev/null"}, "businesses": {}}))
        receiver = C.Receiver(C.parse_settings(json.dumps(settings), self.store), S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30),
                              C.Vault(C.parse_settings(json.dumps(settings), self.store)), log=lambda **f: None)
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:answer"))
        status, doc, *_ = receiver.handle("POST", "/v1/connect/acts/stop", {"authorization": f"Bearer {token}"}, "x",
                                          json.dumps({"company": "bromigos", "stopped": True}).encode())
        self.assertEqual((status, doc["error"]["code"]), (409, "unknown_company"))

    def test_the_settings_are_strict(self):
        base = {"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "auth": {"token_file": "/dev/null"}},
                "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/dev/null"}}
        for tools in ({"admin": "yes"}, {"connections": {"Studio": "token"}}, {"connections": {"studio": "password"}},
                      {"connections": {"stop": "token"}}, {"other": True},
                      {"connections": {"studio": "token"}, "uses": {"other": "the gateway"}},            # a connection it does not name
                      {"connections": {"studio": "token"}, "uses": {"studio": ""}},
                      {"connections": {"studio": "token"}, "uses": {"studio": "two\nlines"}}):
            with self.assertRaises(S.ConfigError, msg=tools):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"tools": tools}})), self.store)


class VaultPrefix(Harness):
    """ticket 1167: where the lab keeps the businesses' entries is the
    configuration's `vault.prefix`, not the engine's code. Every path the
    receiver writes or checks is below it, and none anywhere else; without
    it, the lab's paths as before."""

    BASE = {"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "auth": {"token_file": "/dev/null"}},
            "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/dev/null"}, "businesses": {}}

    def make(self, prefix=None, **more):
        vault = dict(self.BASE["vault"], **({"prefix": prefix} if prefix is not None else {}))
        return C.parse_settings(json.dumps(dict(self.BASE, vault=vault, **more)), self.store)

    def test_the_prefix_is_read_and_held_to_its_shape(self):
        self.assertEqual(self.make().vault_prefix, C.DEFAULT_VAULT_PREFIX, "the lab's own, as before")
        self.assertEqual(self.make("lab/agents").vault_prefix, "lab/agents")
        for bad in ("", "/lab", "lab/", "Lab", "a/b/c/d", "lab//x", "lab/../x", 7):
            with self.assertRaises(S.ConfigError, msg=bad):
                self.make(bad)

    def test_every_write_and_check_stays_below_it(self):
        sent = []
        vault = C.Vault(self.make("lab/agents"), send=lambda method, url, headers, body: sent.append((method, url)) or (204, b""))
        vault.token = lambda: "t"
        for path in ("lab/agents/admin/bromigos", "lab/agents/admin/bromigos-studio"):
            try:
                vault.put(path, {"x": "y"})
            except C.VaultError:
                pass
        for call, path, why in ((vault.put, "fleet/admin/acme", "path_not_a_connection"), (vault.put, "elsewhere/admin/acme", "path_not_a_connection"),
                                (vault.create, "fleet/generated/acme/key", "path_not_generated"),
                                (vault.retire, "fleet/generated/acme/github-app-id", "path_not_retirable"),
                                (vault.patch, "fleet/google/acme/second", "path_not_a_connection")):
            with self.assertRaises(C.VaultError, msg=path) as caught:
                call(path, {"x": "y"}) if call != vault.retire else call(path)
            self.assertEqual(caught.exception.reason, why, path)
        self.assertEqual(vault.below("lab/agents/generated/acme/key"), "generated/acme/key")
        self.assertIsNone(vault.below("lab/agentsx/generated/acme/key"), "a prefix is whole segments")
        self.assertEqual(len(sent), 2, "both writes below the prefix went out")
        self.assertTrue(all("/data/lab/agents/admin/" in url for _method, url in sent), sent)

    def test_a_businesss_google_paths_are_below_it(self):
        google = {"vault_path": "lab/agents/google/bromigos", "clients_path": "lab/agents/connect/bromigos/google-clients", "clients_dir": "/clients",
                  "domain": "example.com"}
        self.assertIn("bromigos", self.make("lab/agents", businesses={"bromigos": {"google": google}}).google)
        with self.assertRaises(S.ConfigError):
            self.make(None, businesses={"bromigos": {"google": google}})


class MailSwitches(Harness):
    """The founders' send and delete switches for the mail desk (docs/mail.md,
    "Send and delete"): a founder turns one on or off, into Vault beside the
    stop, where the lab mounts it for the broker; both start off."""

    def test_on_and_off_into_vault_founders_only(self):
        written, removed = [], []
        put, delete = C.Vault.put, C.Vault.delete
        C.Vault.put = lambda self_, path, data: written.append((path, data))
        C.Vault.delete = lambda self_, path: removed.append(path)
        try:
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "delete", "on": True})
            self.assertEqual((status, doc["status"], doc["row"]), (200, "on", "switches"), doc)
            self.assertIn("Gmail's trash", doc["words"])
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "send", "on": False})
            self.assertEqual((status, doc["status"], doc["row"]), (200, "drafts", "mail"), doc)
            member = KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer"))
            self.assertEqual(self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "send", "on": True}, member)[0], 403)
            for bad in ({"company": "bromigos", "switch": "forward", "on": True}, {"company": "bromigos", "switch": "send", "on": "yes"}):
                self.assertEqual(self.post("/v1/connect/mail/switch", bad)[0], 400, bad)
        finally:
            C.Vault.put, C.Vault.delete = put, delete
        self.assertEqual([p for p, _d in written], ["fleet/admin/bromigos-mail-delete"])
        self.assertEqual(list(written[0][1]), ["mail_delete"])
        self.assertEqual(removed, ["fleet/admin/bromigos-mail-send"])

    def test_the_send_switch_per_mailbox_drafts_ask_auto(self):
        written, removed = [], []
        put, delete = C.Vault.put, C.Vault.delete
        C.Vault.put = lambda self_, path, data: written.append((path, data))
        C.Vault.delete = lambda self_, path: removed.append(path)
        try:
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "send", "connection": "nick", "mode": "ask"})
            self.assertEqual((status, doc["status"], doc["row"], doc["connection"]), (200, "ask", "mail.nick", "nick"), doc)
            self.assertIn("each send waits for a founder's Send", doc["words"])
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "send", "mode": "auto",
                                                                    "auto": ["follow_ups", "known_contacts"], "per_day": 5})
            self.assertEqual((status, doc["status"], doc["row"], doc["per_day"]), (200, "auto", "mail", 5), doc)
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "send", "connection": "default", "mode": "drafts"})
            self.assertEqual((status, doc["status"]), (200, "drafts"), doc)
            for bad in ({"company": "bromigos", "switch": "send", "mode": "always"},
                        {"company": "bromigos", "switch": "send", "mode": "auto"},
                        {"company": "bromigos", "switch": "send", "mode": "auto", "auto": ["everyone"]},
                        {"company": "bromigos", "switch": "send", "mode": "auto", "auto": ["follow_ups"], "per_day": 0},
                        {"company": "bromigos", "switch": "send", "mode": "ask", "auto": ["follow_ups"]},
                        {"company": "bromigos", "switch": "send", "mode": "ask", "on": True},
                        {"company": "bromigos", "switch": "send", "mode": "ask", "connection": "../x"},
                        {"company": "bromigos", "switch": "delete", "on": True, "mode": "ask"}):
                self.assertEqual(self.post("/v1/connect/mail/switch", bad)[0], 400, bad)
            member = KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer"))
            self.assertEqual(self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "send", "mode": "auto",
                                                                   "auto": ["follow_ups"]}, member)[0], 403, "a founder's switch alone")
        finally:
            C.Vault.put, C.Vault.delete = put, delete
        self.assertEqual([p for p, _d in written], ["fleet/admin/bromigos-mail-send-nick", "fleet/admin/bromigos-mail-send"])
        self.assertEqual(json.loads(written[0][1]["mail_send"])["mode"], "ask")
        setting = json.loads(written[1][1]["mail_send"])
        self.assertEqual({k: setting[k] for k in ("mode", "auto", "per_day")}, {"mode": "auto", "auto": ["follow_ups", "known_contacts"], "per_day": 5})
        self.assertEqual(removed, ["fleet/admin/bromigos-mail-send"])
        sys.path.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
        import mail_desk  # noqa: E402  the broker reads what the receiver writes
        self.assertEqual(mail_desk.parse_send_setting(written[1][1]["mail_send"])["auto"], ["follow_ups", "known_contacts"])

    def test_the_read_scope_per_mailbox_all_labels_off(self):
        """The Accounts tab's answer (docs/mail.md, "Read scope"): kept in
        Vault per mailbox, `off` too, in the shape the broker reads."""
        written, removed = [], []
        put, delete = C.Vault.put, C.Vault.delete
        C.Vault.put = lambda self_, path, data: written.append((path, data))
        C.Vault.delete = lambda self_, path: removed.append(path)
        try:
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "read", "scope": "all"})
            self.assertEqual((status, doc["status"], doc["row"], doc["scope"]), (200, "read_all", "mail", "all"), doc)
            self.assertIn("read everything", doc["words"])
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "read", "connection": "nick", "scope": "labels",
                                                                    "labels": ["Ghosts/Check", "Label_12", "Ghosts/Check"]})
            self.assertEqual((status, doc["status"], doc["row"], doc["labels"]), (200, "read_labels", "mail.nick", ["Ghosts/Check", "Label_12"]), doc)
            status, doc, *_ = self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "read", "scope": "off"})
            self.assertEqual((status, doc["status"]), (200, "read_off"), doc)
            self.assertIn("no agent reads it", doc["words"])
            for bad in ({"company": "bromigos", "switch": "read"},
                        {"company": "bromigos", "switch": "read", "scope": "some"},
                        {"company": "bromigos", "switch": "read", "scope": "labels"},
                        {"company": "bromigos", "switch": "read", "scope": "labels", "labels": []},
                        {"company": "bromigos", "switch": "read", "scope": "labels", "labels": ["bad\nlabel"]},
                        {"company": "bromigos", "switch": "read", "scope": "labels", "labels": [f"L{i}" for i in range(51)]},
                        {"company": "bromigos", "switch": "read", "scope": "all", "labels": ["INBOX"]},
                        {"company": "bromigos", "switch": "read", "scope": "all", "mode": "ask"},
                        {"company": "bromigos", "switch": "send", "mode": "ask", "scope": "all"},
                        {"company": "bromigos", "switch": "read", "scope": "all", "connection": "../x"}):
                self.assertEqual(self.post("/v1/connect/mail/switch", bad)[0], 400, bad)
            member = KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer"))
            self.assertEqual(self.post("/v1/connect/mail/switch", {"company": "bromigos", "switch": "read", "scope": "all"}, member)[0], 403,
                             "a founder's choice alone")
        finally:
            C.Vault.put, C.Vault.delete = put, delete
        self.assertEqual([p for p, _d in written], ["fleet/admin/bromigos-mail-read", "fleet/admin/bromigos-mail-read-nick",
                                                    "fleet/admin/bromigos-mail-read"])
        self.assertEqual(removed, [], "`off` is kept: no entry means no choice recorded")
        sys.path.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
        import mail_desk  # noqa: E402  the broker reads what the receiver writes
        self.assertEqual([mail_desk.parse_read_scope(d["mail_read"]) for _p, d in written],
                         [{"scope": "all", "labels": []}, {"scope": "labels", "labels": ["Ghosts/Check", "Label_12"]}, {"scope": "off", "labels": []}])
        self.assertEqual((C.MAIL_SEND_MODES, C.MAIL_AUTO_RULES), (mail_desk.SEND_MODES, mail_desk.AUTO_RULES), "one set of words")


class ClaudePool(Harness):
    """`bromigos connect claude` (docs/accounts.md, "The Claude pool"): one subscription into the
    pool every company shares, by a founder of the business whose entry holds it; that account's
    fields alone, patched, never read; nothing of the token answered or logged."""

    TOKEN = "sk-ant-oat01-" + "T" * 60 + "wxyz"

    def more_settings(self, d: str) -> dict:
        return {"claude_pool": {"business": "bromigos", "shared_with": ["northwind"]}}

    def setUp(self):
        super().setUp()
        self.patches, self.vault_status, self.lines = [], 204, []
        self.receiver.log = lambda **f: self.lines.append(f)

    def send(self, method, url, headers, body, timeout=15.0):
        if "/v1/secret/data/fleet/accounts/" in url:
            self.patches.append((method, url.split("/v1/secret/data/", 1)[1], headers.get("Content-Type"), json.loads(body)))
            return self.vault_status, b""
        return super().send(method, url, headers, body, timeout)

    def test_a_founder_adds_one_for_every_company(self):
        status, doc, *_ = self.post("/v1/connect/claude/store", {"number": 3, "token": self.TOKEN, "label": "Bromigos address", "surface": "cli"})
        self.assertEqual(status, 200, doc)
        [(method, path, kind, sent)] = self.patches
        today = time.strftime("%Y-%m-%d", time.gmtime())
        self.assertEqual((method, path, kind), ("PATCH", "fleet/accounts/bromigos", "application/merge-patch+json"))
        self.assertEqual(sent, {"data": {"claude_3": self.TOKEN, "claude_3_issued": today, "claude_3_label": "Bromigos address"}})
        self.assertEqual((doc["row"], doc["number"], doc["companies"], doc["stored"]), ("claude_3", 3, ["bromigos", "northwind"], [{"field": "claude_3", "ends_in": C.ends_in(self.TOKEN)}]))
        self.assertIn("Every company's broker (bromigos, northwind)", doc["words"])
        everything = json.dumps([doc, self.lines, self.recorded])
        self.assertNotIn(self.TOKEN, everything, "never answered, logged or recorded")
        self.assertEqual(self.recorded[-1][1]["events"][0]["payload"]["connection"], "claude_3")

    def test_a_label_alone_and_a_rotation(self):
        self.assertEqual(self.post("/v1/connect/claude/store", {"number": 1, "label": "personal"})[0], 200)
        self.assertEqual(self.patches[-1][3], {"data": {"claude_1_label": "personal"}})
        status, doc, *_ = self.post("/v1/connect/claude/store", {"number": 2, "token": self.TOKEN, "rotate": True, "issued": "2026-11-30"})
        self.assertEqual(status, 200, doc)
        self.assertEqual(self.patches[-1][3], {"data": {"claude_2": self.TOKEN, "claude_2_issued": "2026-11-30"}})
        self.assertIn("Rotated Claude account 2", doc["words"])

    def test_refusals_before_vault(self):
        member = KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer"))
        self.assertEqual(self.post("/v1/connect/claude/store", {"number": 3, "token": self.TOKEN}, member)[0], 403)
        for bad in ({"number": 0, "token": self.TOKEN}, {"number": 100, "token": self.TOKEN}, {"number": True, "token": self.TOKEN},
                    {"number": 3, "token": "sk-ant-api03-" + "x" * 60}, {"number": 3, "token": self.TOKEN + " "},
                    {"number": 3, "token": self.TOKEN, "issued": "2999-01-01"}, {"number": 3, "label": "x" * 41},
                    {"number": 3, "label": "<script>"}, {"number": 3}, {"number": 3, "rotate": True, "label": "x"},
                    {"number": 3, "token": self.TOKEN, "company": "northwind"}):
            status, _doc, *_ = self.post("/v1/connect/claude/store", bad)
            self.assertEqual(status, 400, bad)
        self.assertEqual(self.patches, [])
        self.vault_status = 404
        status, doc, *_ = self.post("/v1/connect/claude/store", {"number": 3, "token": self.TOKEN})
        self.assertEqual((status, doc["error"]["code"]), (404, "no_pool_entry"))

    def test_only_its_own_fields(self):
        vault = C.Vault(self.settings, send=self.send)
        for number, data in ((3, {"claude_2": "x"}), (3, {"lead_token": "x"}), (3, {"gateway_key": "x"}), (0, {"claude_0": "x"}), (3, {})):
            with self.assertRaises(C.VaultError):
                vault.patch_account("bromigos", number, data)
        self.assertEqual(self.patches, [])

    def test_without_a_pool_in_the_settings(self):
        self.receiver.settings = dataclasses.replace(self.receiver.settings, claude_pool=None)
        self.assertEqual(self.post("/v1/connect/claude/store", {"number": 3, "token": self.TOKEN})[0], 404)
        for bad in ({"business": "bromigos"}, {"business": "bromigos", "shared_with": ["bromigos"]}, {"business": "Bad", "shared_with": []}):
            with self.assertRaises(S.ConfigError):
                C.parse_settings(json.dumps({"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "auth": {"token_file": "/x"}},
                                             "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}, "businesses": {},
                                             "claude_pool": bad}), self.store)


class StopBell(Harness):
    """The founders' stop, told at once (docs/connections.md, "Tokens and the
    stop"): after the stop's entry changed in Vault (a stand-in here), the
    receiver rings the business's broker on its stop port with the bell's
    token, and answers "in effect" with the measured seconds; when the
    broker can't be told, the stop still lands by the lab's copy and the
    answer says so."""

    BELL = "s" * 48

    def setUp(self):
        super().setUp()
        d = self.dir.name
        with open(os.path.join(d, "stop_bell"), "w", encoding="ascii") as handle:
            handle.write(self.BELL)
        raw = json.loads(json.dumps({
            "public_base": PUBLIC, "google_auth_url": AUTH_URL, "google_token_url": TOKEN_URL,
            "vault": {"addr": "http://vault.test:8200", "mount": "secret", "auth": {"token_file": os.path.join(d, "vault_token")}},
            "writer": {"url": "http://store.test:8091/v1/append", "token_file": os.path.join(d, "writer_connect")},
            "stop_bell": {"token_file": os.path.join(d, "stop_bell"), "brokers": {"bromigos": "http://agent-broker.agent-broker.svc.cluster.local:8088"}},
            "businesses": {"bromigos": {"tools": {"stop": True}}}}))
        self.raw_settings = raw
        self.settings = C.parse_settings(json.dumps(raw), self.store)
        self.vault_calls, self.bells, self.broker_answer = [], [], "echo"
        jwks = S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30)
        self.receiver = C.Receiver(self.settings, jwks, C.Vault(self.settings, send=self.send), send=self.send, log=lambda **f: None)

    def send(self, method, url, headers, body, timeout=15.0):
        if url.startswith("http://vault.test:8200/"):
            self.vault_calls.append((method, url))
            return 204, b""
        if url.startswith("http://agent-broker."):
            if self.broker_answer == "down":
                raise ConnectionRefusedError()
            sent = json.loads(body)
            self.bells.append((url, headers["Authorization"], sent, timeout))
            stopped = sent["stopped"] if self.broker_answer == "echo" else not sent["stopped"]
            return 200, json.dumps({"business": sent["business"], "stopped": stopped, "file": False}).encode()
        return super().send(method, url, headers, body, timeout)

    def test_a_pull_and_a_lift_are_in_effect_with_their_seconds(self):
        for stopped, word in ((True, "refused now"), (False, "acts go on now")):
            status, doc, *_ = self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": stopped})
            self.assertEqual(status, 200, doc)
            self.assertIs(doc["in_effect"], True)
            self.assertLess(doc["in_effect_s"], 10.0)
            self.assertIn(word, doc["words"])
            self.assertIn(f"in effect in {doc['in_effect_s']:g} s", doc["words"])
        self.assertEqual([m for m, _u in self.vault_calls], ["POST", "DELETE"], "the entry first, then the bell")
        self.assertEqual([(u, a, b) for u, a, b, _t in self.bells],
                         [("http://agent-broker.agent-broker.svc.cluster.local:8088/v1/stop", f"Bearer {self.BELL}", {"business": "bromigos", "stopped": True}),
                          ("http://agent-broker.agent-broker.svc.cluster.local:8088/v1/stop", f"Bearer {self.BELL}", {"business": "bromigos", "stopped": False})])
        self.assertLessEqual(self.bells[0][3], C.STOP_BELL_SECONDS)

    def test_a_broker_that_cannot_be_told_and_the_file_still_lands(self):
        for answer, why in (("down", "broker_unreachable:ConnectionRefusedError"), ("wrong", "broker_answered_200")):
            self.broker_answer = answer
            status, doc, *_ = self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True})
            self.assertEqual((status, doc["status"], doc["in_effect"], doc["in_effect_s"], doc["why"]), (200, "stored", False, None, why))
            self.assertIn("within about 10 minutes", doc["words"])
            self.assertIn("couldn't be told at once", doc["words"])
        self.assertEqual(len(self.vault_calls), 2, "the entry was written each time: the stop lands by the lab's copy")

    def test_no_bell_without_its_token(self):
        os.remove(os.path.join(self.dir.name, "stop_bell"))
        status, doc, *_ = self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True})
        self.assertEqual((status, doc["in_effect"], doc["why"]), (200, False, "no_stop_token"))
        self.assertEqual(self.bells, [])

    def test_the_bells_settings_are_strict(self):
        for bell in ({"token_file": "/x"}, {"token_file": "/x", "brokers": {"northwind": "http://agent-broker.x:8088"}},
                     {"token_file": "/x", "brokers": {"bromigos": "https://agent-broker.x:8088"}},
                     {"token_file": "/x", "brokers": {"bromigos": "http://agent-broker.x:8088/v1/stop"}}, {"token_file": "/x", "brokers": {}, "x": 1}):
            with self.assertRaises(S.ConfigError, msg=bell):
                C.parse_settings(json.dumps(dict(self.raw_settings, stop_bell=bell)), self.store)


class CreateOnlyVault(Harness):
    """A stand-in Vault that answers as the real one does under the
    create-only policy (proved against the real one in WithVault): a new
    entry 200; one that is there 403, as an update the policy lacks;
    capabilities-self ["create"] on generated/<company>/<name>, ["deny"]
    elsewhere."""

    def setUp(self):
        super().setUp()
        self.stored, self.vault_calls, self.policy, self.retire_policy = {}, [], True, True
        self.logged = []
        self.receiver.vault = C.Vault(self.settings, send=self.vault_send)
        self.receiver.log = lambda **fields: self.logged.append(fields)

    def vault_send(self, method, url, headers, body, timeout=15.0):
        path = url.split("/v1/", 1)[1]
        self.vault_calls.append((method, path))
        if path == "sys/capabilities-self":
            (wanted,) = json.loads(body)["paths"]
            allowed = self.policy and re.fullmatch(r"secret/data/fleet/generated/[^/]+/[^/]+", wanted)
            return 200, json.dumps({wanted: ["create"] if allowed else ["deny"], "capabilities": ["create"] if allowed else ["deny"]}).encode()
        if method == "DELETE" and path.startswith("secret/metadata/"):
            # The retire stanza: delete on generated/+/github-app-* metadata, and nothing else.
            if not (self.policy and self.retire_policy and re.fullmatch(r"secret/metadata/fleet/generated/[^/]+/github-app-[^/]+", path)):
                return 403, b'{"errors":["1 error occurred:\n\t* permission denied\n\n"]}'
            self.stored.pop(path.replace("secret/metadata/", "secret/data/", 1), None)
            return 204, b""
        data = json.loads(body)
        if not self.policy:
            return 403, b'{"errors":["1 error occurred:\\n\\t* permission denied\\n\\n"]}'
        if data.get("options") != {"cas": 0}:
            return 400, b'{"errors":["not a create"]}'
        if path in self.stored:
            return 403, b'{"errors":["1 error occurred:\\n\\t* permission denied\\n\\n"]}'
        self.stored[path] = data["data"]
        return 200, b'{"data":{"version":1}}'


class CompanySetup(CreateOnlyVault):
    """`bromigos company setup` (docs/connections.md, "Company setup")."""

    def setup(self, check=False, token=None, company="bromigos"):
        return self.post("/v1/connect/company/setup", {"company": company, "check": check, "surface": "cli"}, token)

    def test_an_owner_makes_each_once_and_no_value_is_ever_said(self):
        status, doc, *_ = self.setup()
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["secrets"], [{"name": "session-key", "state": "made"}, {"name": "webhook_secret", "state": "made"}])
        self.assertEqual((doc["schema"], doc["company"], doc["check"], doc["remains"]), (1, "bromigos", False, [GATEWAY_REMAINS]))
        values = [entry["value"] for entry in self.stored.values()]
        self.assertEqual(sorted(self.stored), ["secret/data/fleet/generated/bromigos/session-key", "secret/data/fleet/generated/bromigos/webhook_secret"])
        for value in values:
            self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
        self.assertNotEqual(values[0], values[1])
        for said in (json.dumps(doc), json.dumps(self.logged), json.dumps(self.recorded)):
            for value in values:
                self.assertNotIn(value, said)
            self.assertNotIn("fleet/generated", said)
        ((_h, sent),) = self.recorded
        self.assertEqual((sent["events"][0]["payload"]["connection"], sent["events"][0]["payload"]["action"]), ("setup", "stored"))
        # Again: each is there already, nothing changes, nothing is recorded.
        before = dict(self.stored)
        status, doc, *_ = self.setup()
        self.assertEqual([r["state"] for r in doc["secrets"]], ["already", "already"])
        self.assertEqual(self.stored, before)
        self.assertEqual(len(self.recorded), 1)
        self.assertIn("Made 0, 2 there already, 0 failed.", doc["words"])

    def test_check_writes_nothing_and_says_only_what_it_can(self):
        status, doc, *_ = self.setup(check=True)
        self.assertEqual(status, 200, doc)
        self.assertEqual([r["state"] for r in doc["secrets"]], ["would_make", "would_make"])
        self.assertEqual(self.stored, {})
        self.assertEqual({m for m, _p in self.vault_calls}, {"POST"})
        self.assertEqual({p for _m, p in self.vault_calls}, {"sys/capabilities-self"})
        self.assertIn("cannot tell which are there already", doc["words"])
        self.policy = False
        status, doc, *_ = self.setup(check=True)
        self.assertEqual([(r["state"], r["why"]) for r in doc["secrets"]], [("failed", "the receiver's Vault policy does not let it make this one")] * 2)

    def test_a_refusal_the_policy_does_not_explain_is_a_failure_never_already(self):
        """A 403 reads as `already` only when the token may create that path:
        without the policy (or with a revoked token) it is a failure."""
        self.policy = False
        status, doc, *_ = self.setup()
        self.assertEqual(status, 200)
        self.assertEqual([(r["state"], r["why"]) for r in doc["secrets"]], [("failed", "vault_refused (403)")] * 2)
        self.assertEqual(self.recorded, [])

    def test_only_an_owner_of_that_company(self):
        self.assertEqual(self.setup(token=KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertEqual(self.setup(token=KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.setup(token=KEYS.token(scp=("lab:read",)))[0], 403, "a reading token never makes anything")
        self.assertEqual(self.receiver.handle("POST", "/v1/connect/company/setup", {}, "192.0.2.5", b'{"company": "bromigos"}')[0], 401)
        self.assertEqual(self.setup(token=KEYS.token(sub=COFOUNDER, scp=("lab:read", "ghosts:answer")))[0], 200, "every owner")
        self.assertEqual(self.stored and len(self.stored), 2)

    def test_what_the_settings_do_not_name_and_bodies_out_of_shape(self):
        self.assertEqual(self.setup(company="example-co", token=KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 403)
        for body in ({"company": "bromigos", "check": "yes"}, {"company": "bromigos", "extra": 1}, {}):
            self.assertEqual(self.post("/v1/connect/company/setup", body)[0], 400, body)
        with self.assertRaises(C.VaultError):
            self.receiver.vault.create("fleet/generated/bromigos/a/b", {"value": "x"})
        with self.assertRaises(C.VaultError):
            self.receiver.vault.create("fleet/admin/bromigos", {"value": "x"})
        self.assertEqual(self.stored, {})

    def test_the_receiver_makes_what_is_missing_at_start_with_no_command(self):
        """At start (make_generated), every company's generated names are
        made where missing, as company setup makes them: no caller, nothing
        recorded, names and states alone in the log; again, nothing changes."""
        self.assertTrue(C.make_generated(self.receiver))
        self.assertEqual(sorted(self.stored), ["secret/data/fleet/generated/bromigos/session-key",
                                               "secret/data/fleet/generated/bromigos/webhook_secret"])
        values = [entry["value"] for entry in self.stored.values()]
        for value in values:
            self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.logged, [{"event": "generated_at_start", "company": "bromigos",
                                        "states": {"session-key": "made", "webhook_secret": "made"}}])
        for value in values:
            self.assertNotIn(value, json.dumps(self.logged))
        before = dict(self.stored)
        self.assertTrue(C.make_generated(self.receiver))
        self.assertEqual(self.stored, before, "never changed")
        self.assertEqual(self.logged[-1]["states"], {"session-key": "already", "webhook_secret": "already"})

    def test_a_pass_that_fails_is_tried_again_until_it_is_done(self):
        self.policy = False
        self.assertFalse(C.make_generated(self.receiver))
        self.assertEqual(self.logged[-1]["states"], {"session-key": "failed: vault_refused (403)", "webhook_secret": "failed: vault_refused (403)"})
        stop, tries, real = threading.Event(), [], C.make_generated

        def again(receiver):
            tries.append(1)
            self.policy = len(tries) > 1          # the second pass can write
            return real(receiver)
        with mock.patch.object(C, "make_generated", again), mock.patch.object(C, "GENERATED_RETRY_SECONDS", 0):
            C._make_generated_until_done(self.receiver, stop)
        self.assertEqual(len(tries), 2)
        self.assertEqual(len(self.stored), 2)

    def test_settings_hold_what_to_make(self):
        base = json.loads(json.dumps({"public_base": PUBLIC, "vault": {"addr": "http://vault.test:8200", "auth": {"token_file": "/x"}},
                                      "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}}))
        ok = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"generated": [{"name": "k", "kind": "hex32"}], "remains": ["a line"]}})), self.store)
        self.assertEqual(ok.setup["bromigos"], C.SetupSite((("k", "hex32"),), ("a line",)))
        for bad in ({"generated": [{"name": "k", "kind": "hex64"}]}, {"generated": [{"name": "K", "kind": "hex32"}]},
                    {"generated": [{"name": "k", "kind": "hex32"}, {"name": "k", "kind": "hex32"}]}, {"generated": [{"name": "k"}]},
                    {"generated": {"k": "hex32"}}, {"remains": ["two\nlines"]}, {"remains": "a line"}, {"generated": [{"name": "a/b", "kind": "hex32"}]}):
            with self.assertRaises(S.ConfigError, msg=bad):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": bad})), self.store)


class SeatSsoKey(CreateOnlyVault):
    """The agent seats' sign-in key (docs/agent-seat-sso.md): the receiver
    makes it once as a generated `saml-key` (the key and its certificate in
    one entry), and answers an owner the certificate and the values Google
    Admin takes, never the key."""

    def setUp(self):
        super().setUp()
        self.certs = os.path.join(self.dir.name, "seat-sso")
        site = C.SetupSite((("seat-sso", "saml-key"),), ())
        self.receiver.settings = dataclasses.replace(self.settings, setup={"bromigos": site}, seat_sso_dir=self.certs)

    def test_made_once_as_a_key_and_its_own_certificate_and_never_said(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        status, doc, *_ = self.post("/v1/connect/company/setup", {"company": "bromigos", "surface": "cli"})
        self.assertEqual((status, doc["secrets"]), (200, [{"name": "seat-sso", "state": "made"}]), doc)
        entry = self.stored["secret/data/fleet/generated/bromigos/seat-sso"]
        self.assertEqual(set(entry), {"value", "certificate"})
        key = serialization.load_pem_private_key(entry["value"].encode(), password=None)
        cert = x509.load_pem_x509_certificate(entry["certificate"].encode())
        self.assertEqual(key.key_size, 2048)
        der = serialization.PublicFormat.SubjectPublicKeyInfo
        self.assertEqual(key.public_key().public_bytes(serialization.Encoding.DER, der), cert.public_key().public_bytes(serialization.Encoding.DER, der))
        self.assertIn("bromigos agent seats sign-in", cert.subject.rfc4514_string())
        self.assertGreater((cert.not_valid_after_utc - cert.not_valid_before_utc).days, 3600)
        for said in (json.dumps(doc), json.dumps(self.logged), json.dumps(self.recorded)):
            self.assertNotIn("PRIVATE KEY", said)
            self.assertNotIn(entry["certificate"].splitlines()[1], said)
        # There already: never made again (a new key would cut the seat off Google).
        self.assertEqual(self.post("/v1/connect/company/setup", {"company": "bromigos"})[1]["secrets"], [{"name": "seat-sso", "state": "already"}])
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/seat-sso"], entry)
        # At start, by itself, the same.
        self.stored.clear()
        self.assertTrue(C.make_generated(self.receiver))
        self.assertEqual(set(self.stored["secret/data/fleet/generated/bromigos/seat-sso"]), {"value", "certificate"})

    def test_each_key_is_new(self):
        a, b = C.generated_fields("saml-key", "bromigos"), C.generated_fields("saml-key", "bromigos")
        self.assertNotEqual(a["value"], b["value"])
        self.assertRegex(C.generated_fields("hex32", "bromigos")["value"], r"\A[0-9a-f]{64}\Z")

    def test_an_owner_reads_the_certificate_and_the_values_never_the_key(self):
        pair = C.seat_sso_pair("bromigos")
        os.makedirs(os.path.join(self.certs, "bromigos"))
        with open(os.path.join(self.certs, "bromigos", "certificate"), "w", encoding="ascii") as handle:
            handle.write(pair["certificate"])
        status, doc, *_ = self.post("/v1/connect/seat-sso", {"company": "bromigos", "surface": "cli"})
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["sign_in_url"], doc["entity_id"]), ("https://seat-sso.bromigos.org/bromigos/sso", "https://seat-sso.bromigos.org/bromigos"))
        self.assertEqual(doc["certificate"], pair["certificate"])
        self.assertRegex(doc["certificate_sha256"], r"\A[0-9a-f]{64}\Z")
        self.assertNotIn("PRIVATE", json.dumps(doc))
        self.assertEqual(self.post("/v1/connect/seat-sso", {"company": "bromigos"}, KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertEqual(self.post("/v1/connect/seat-sso", {"company": "bromigos"}, KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.post("/v1/connect/seat-sso", {"company": "bromigos", "key": True})[0], 400)

    def test_not_made_yet_or_not_set_up_says_what_to_do(self):
        status, doc, *_ = self.post("/v1/connect/seat-sso", {"company": "bromigos"})
        self.assertEqual((status, doc["error"]["code"]), (409, "no_certificate"), doc)
        self.assertIn("bromigos company setup bromigos", doc["error"]["message"])
        self.receiver.settings = dataclasses.replace(self.receiver.settings, seat_sso_dir="")
        status, doc, *_ = self.post("/v1/connect/seat-sso", {"company": "bromigos"})
        self.assertEqual((status, doc["error"]["code"]), (409, "not_set_up"))

    def test_an_owner_records_the_profile_once_for_the_seat_on_the_companys_domain(self):
        profile = {"company": "bromigos", "seat": "Agent@bromigos.example", "sp_entity_id": "https://accounts.google.com/samlrp/metadata?rpid=03abc",
                   "acs": "https://accounts.google.com/samlrp/acs?rpid=03abc", "surface": "cli"}
        status, doc, *_ = self.post("/v1/connect/seat-sso/profile", profile)
        self.assertEqual((status, doc["state"], doc["seat"]), (200, "made", "agent@bromigos.example"), doc)
        entry = self.stored["secret/data/fleet/generated/bromigos/seat-sso-profile"]
        self.assertEqual(json.loads(entry["value"]), {"seat": "agent@bromigos.example", "sp_entity_id": profile["sp_entity_id"], "acs": profile["acs"]})
        # Once: never changed here.
        status, doc, *_ = self.post("/v1/connect/seat-sso/profile", dict(profile, seat="other@bromigos.example"))
        self.assertEqual((status, doc["state"]), (200, "already"))
        self.assertIn("vault kv metadata delete", doc["words"])
        self.assertEqual(json.loads(self.stored["secret/data/fleet/generated/bromigos/seat-sso-profile"]["value"])["seat"], "agent@bromigos.example")

    def test_a_profile_refused_out_of_shape_off_the_domain_or_not_an_owners(self):
        good = {"company": "bromigos", "seat": "agent@bromigos.example", "sp_entity_id": "https://accounts.google.com/samlrp/03abc",
                "acs": "https://accounts.google.com/samlrp/03abc/acs"}
        for bad, code in (({"seat": "agent@elsewhere.example"}, "not_own_domain"), ({"seat": "founder"}, "not_own_domain"),
                          ({"acs": "https://accounts.google.com/a/bromigos.example/acs"}, "not_a_profile"),
                          ({"acs": "https://accounts.google.com/samlrp/../a/bromigos.example/acs"}, "not_a_profile"),
                          ({"acs": "https://accounts.google.com/samlrp/03zzz/acs"}, "not_a_profile"),
                          ({"acs": "https://accounts.google.com/samlrp/03abc/acs?next=x"}, "not_a_profile"),
                          ({"key": "x"}, "bad_request")):
            status, doc, *_ = self.post("/v1/connect/seat-sso/profile", dict(good, **bad))
            self.assertEqual((status, doc["error"]["code"]), (400, code), bad)
        self.assertEqual(self.post("/v1/connect/seat-sso/profile", good, KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertFalse([k for k in self.stored if k.endswith("seat-sso-profile")])
        self.assertEqual(self.post("/v1/connect/seat-sso/profile", good)[0], 200)

    def test_settings_take_a_folder_or_nothing(self):
        raw = json.loads(json.dumps({"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "auth": {"token_file": "/x"}},
                                     "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}, "businesses": {}}))
        self.assertEqual(C.parse_settings(json.dumps(dict(raw, seat_sso={"dir": "/seat-sso"})), self.store).seat_sso_dir, "/seat-sso")
        self.assertEqual(C.parse_settings(json.dumps(raw), self.store).seat_sso_dir, "")
        for bad in ({"dir": "relative"}, {"dir": "/x", "key": "/y"}, "/x"):
            with self.assertRaises(S.ConfigError):
                C.parse_settings(json.dumps(dict(raw, seat_sso=bad)), self.store)


class GitHubConnect(CreateOnlyVault):
    """`bromigos connect github` (docs/connections.md, "The egress App"):
    the manifest, GitHub's two callbacks by a state the receiver issued and
    hasn't used, the three entries written create-only the moment each is
    known, the key never kept, said or logged, and the listing from the
    company's broker. The stand-in Vault answers as the real one does under
    the create-only policy (proved against the real one in WithVault)."""

    BELL = "s" * 48

    def more_settings(self, d: str) -> dict:
        with open(os.path.join(d, "stop_bell"), "w", encoding="ascii") as handle:
            handle.write(self.BELL)
        return {"public_bases": [LAN], "stop_bell": {"token_file": os.path.join(d, "stop_bell"),
                                                     "brokers": {"bromigos": "http://agent-broker.agent-broker.svc.cluster.local:8088"}}}

    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.receiver.github_states.clock = lambda: self.now

    def gh_start(self, check=False, token=None, **more):
        return self.post("/v1/connect/github/start", dict({"company": "bromigos", "check": check, "surface": "cli"}, **more), token)

    def browser(self, path, query):
        answer = self.receiver.handle("GET", f"{path}?{urllib.parse.urlencode(query)}", {}, "192.0.2.6", b"")
        self.assertIsInstance(answer, S.Download)
        return answer.status, answer.headers, html.unescape(b"".join(answer.chunks).decode("utf-8"))

    def create(self, doc, **kind):
        """The owner's first click: GitHub makes the App and sends the browser back with a code."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))
        code = self.github_apps.created(doc["manifest"], "bromigos-example", **kind)
        return self.browser(C.GITHUB_CREATED_PATH, {"code": code, "state": query["state"]})

    def said(self):
        return json.dumps(self.logged) + json.dumps(self.recorded)

    def test_the_manifest_is_read_only_by_construction(self):
        status, doc, *_ = self.gh_start()
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["manifest"], {
            "name": "bromigos lab reader", "url": "https://bromigos.example", "public": False,
            "default_permissions": {"contents": "read", "metadata": "read"}, "default_events": [],
            "hook_attributes": {"url": "https://bromigos.example", "active": False},
            "redirect_url": PUBLIC + "/v1/connect/github/created", "setup_url": PUBLIC + "/v1/connect/github/installed"})
        self.assertRegex(doc["post_url"], r"\Ahttps://github\.com/organizations/bromigos-example/settings/apps/new\?state=[A-Za-z0-9_-]{43}\Z")
        self.assertEqual((doc["status"], doc["org"], doc["permissions"]), ("started", "bromigos-example", {"contents": "read", "metadata": "read"}))
        self.assertEqual(self.stored, {}, "Start writes nothing")
        self.assertEqual(self.listings[0][1:], ("Bearer " + self.BELL, {"business": "bromigos"}), "it asked the broker whether an App is there")

    def test_create_then_install_writes_each_entry_once_and_never_says_the_key(self):
        status, doc, *_ = self.gh_start()
        status, headers, _text = self.create(doc)
        self.assertEqual(status, 303)
        install = headers["Location"]
        self.assertRegex(install, r"\Ahttps://github\.com/apps/bromigos-lab-reader-1/installations/new\?state=[A-Za-z0-9_-]{43}\Z")
        base = "secret/data/fleet/generated/bromigos/"
        self.assertEqual(self.stored, {base + "github-app-id": {"value": "4001"}, base + "github-app-key": {"value": self.github_apps.pem(1)}})
        self.assertEqual([c[2].get("Authorization") for c in self.github_apps.calls], [None], "the conversion takes no token")
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["app"], [e["state"] for e in flow["entries"]]),
                         ("installing", {"name": "bromigos lab reader", "slug": "bromigos-lab-reader-1"}, ["made", "made"]))
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(install).query))["state"]
        self.assertNotEqual(state, dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"], "a state per callback")
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55501", "setup_action": "install", "state": state})
        self.assertEqual(status, 200, text)
        self.assertIn("bromigos lab reader is installed", text)
        self.assertEqual(self.stored[base + "github-app-installation"], {"value": "55501"})
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], [e["state"] for e in flow["entries"]]), ("done", ["made", "made", "made"]))
        for kept in (self.said(), json.dumps(flow), json.dumps(doc), text):
            for secret in ("RSA PRIVATE", "BBBBBBBB", "cs_ccc", "ws_www"):
                self.assertNotIn(secret, kept)
        self.assertEqual([b["events"][0]["payload"]["connection"] for _h, b in self.recorded], ["github"])
        self.assertIn("made the GitHub App bromigos lab reader", self.recorded[0][1]["events"][0]["payload"]["words"])

    def test_a_used_unknown_expired_or_other_steps_state_gets_a_plain_page(self):
        status, doc, *_ = self.gh_start()
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        self.assertEqual(self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "1", "state": state})[0], 400, "the other step's state")
        self.assertEqual(self.create(doc)[0], 303)
        stale = "This link was already used, or is from an older try. Run `bromigos connect github --company bromigos` again."
        code = self.github_apps.created(doc["manifest"], "bromigos-example")
        status, _h, text = self.browser(C.GITHUB_CREATED_PATH, {"code": code, "state": state})
        self.assertEqual(status, 400)
        self.assertIn(stale, text)
        status, _h, text = self.browser(C.GITHUB_CREATED_PATH, {"code": code, "state": "x" * 43})
        self.assertIn("Run `bromigos connect github --company NAME` again.", text)
        self.assertEqual(self.browser(C.GITHUB_CREATED_PATH, {"code": code})[0], 400)
        # An hour on, the install link is stale too, and the flow says so.
        install = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.receiver.github_states.get(doc["flow"]).install_url).query))["state"]
        self.now += C.GITHUB_FLOW_SECONDS + 1
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "1", "state": install})
        self.assertEqual(status, 400)
        self.assertIn(stale, text)
        self.assertEqual(self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]["state"], "refused")
        self.assertNotIn("secret/data/fleet/generated/bromigos/github-app-installation", self.stored)

    def test_a_second_run_says_already(self):
        self.broker_listing = (200, json.dumps({"business": "bromigos", "repositories": ["app"], "missing": [], "compared": True,
                                                "permissions": {"contents": "read", "metadata": "read"}, "calls": 3}).encode())
        status, doc, *_ = self.gh_start()
        self.assertEqual((status, doc["status"]), (200, "already"))
        self.assertEqual(doc["entries"], [{"name": n, "state": "already"} for n in C.GITHUB_ENTRIES])
        self.assertEqual(doc["reads"]["repositories"], ["app"])
        self.assertNotIn("flow", doc)
        # The broker can't see it yet, but Vault holds an App: the new one is not kept, and the page says so.
        self.broker_listing = (503, b'{"error":"unavailable","reason":"no_app"}')
        self.stored["secret/data/fleet/generated/bromigos/github-app-id"] = {"value": "1"}
        status, doc, *_ = self.gh_start()
        status, _h, text = self.create(doc)
        self.assertEqual(status, 400)
        self.assertIn("so this new one couldn't be kept. Run `bromigos connect github --company bromigos` again in ten minutes", text)
        self.assertIn("https://github.com/organizations/bromigos-example/settings/apps/bromigos-lab-reader-1/advanced", text)
        self.assertNotIn("secret/data/fleet/generated/bromigos/github-app-key", self.stored, "the key of an App not kept is not written")
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["error"], flow["entries"]), ("refused", "already", [{"name": "github-app-id", "state": "already"}]))

    def test_an_app_that_could_write_or_is_another_accounts_is_never_kept(self):
        for kind, why in (({"permissions": {"contents": "write", "metadata": "read"}}, "permissions aren't exactly"),
                          ({"owner": "someone-else"}, "it belongs to someone-else")):
            status, doc, *_ = self.gh_start()
            status, _h, text = self.create(doc, **kind)
            self.assertEqual(status, 400)
            self.assertIn(why, text)
            self.assertEqual(self.stored, {})

    def test_a_code_github_does_not_take_stores_nothing(self):
        status, doc, *_ = self.gh_start()
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        status, _h, text = self.browser(C.GITHUB_CREATED_PATH, {"code": "v1.notacodegithubmade", "state": state})
        self.assertEqual(status, 400)
        self.assertIn("didn't accept the App's code (404)", text)
        self.assertEqual(self.stored, {})

    def test_github_returns_the_browser_to_the_address_the_computer_reached(self):
        """The rule: the return address is one the person's own computer can
        reach. A Start from the LAN's name gets the LAN's return addresses, one
        from the private network's name gets those; a Start that names no
        address (an older command) gets public_base, as before."""
        for given, base in ((LAN, LAN), (LAN + "/", LAN), (LAN.upper(), LAN), (PUBLIC, PUBLIC), (None, PUBLIC)):
            more = {} if given is None else {"base": given}
            status, doc, *_ = self.gh_start(**more)
            self.assertEqual(status, 200, doc)
            self.assertEqual((doc["manifest"]["redirect_url"], doc["manifest"]["setup_url"]),
                             (base + C.GITHUB_CREATED_PATH, base + C.GITHUB_INSTALLED_PATH), given)
        status, doc, *_ = self.gh_start(check=True, base=LAN)
        self.assertEqual((status, doc["returns_to"]), (200, LAN))

    def test_an_address_the_lab_does_not_serve_is_refused_and_nothing_is_issued(self):
        flows = dict(self.receiver.github_states._flows)
        for bad in ("https://sessions.elsewhere.example", "http://sessions-home.example", "https://evil.example/v1/connect", "", 7,
                    "https://sessions-home.example.evil.example"):
            for check in (False, True):
                status, doc, *_ = self.gh_start(check=check, base=bad)
                self.assertEqual((status, doc["error"]["code"]), (400, "unknown_base"), (bad, doc))
                self.assertIn(LAN, doc["error"]["message"])
                self.assertIn(PUBLIC, doc["error"]["message"])
        self.assertEqual(self.receiver.github_states._flows, flows, "no flow and no state was issued")
        self.assertEqual(self.vault_calls, [], "nothing was asked of Vault")
        self.assertEqual(self.stored, {})
        self.assertEqual(self.gh_start(token=KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")), base="https://x.example")[0], 403,
                         "a member learns nothing of the lab's addresses")

    def test_a_lan_start_end_to_end_with_its_state_bound_and_single_use(self):
        status, doc, *_ = self.gh_start(base=LAN)
        self.assertEqual(status, 200, doc)
        first = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        status, headers, _text = self.create(doc)
        self.assertEqual(status, 303)
        status, _h, text = self.browser(C.GITHUB_CREATED_PATH, {"code": "v1.abcdefgh12345678", "state": first})
        self.assertEqual(status, 400, "Create's state works once")
        self.assertIn("already used", text)
        install = headers["Location"]
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(install).query))["state"]
        self.assertTrue(doc["manifest"]["setup_url"].startswith(LAN + "/"))
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55501", "state": state})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/github-app-installation"], {"value": "55501"})
        flow = self.receiver.github_states.get(doc["flow"])
        self.assertEqual((flow.company, flow.sub, flow.status), ("bromigos", OWNER, "done"), "bound to the owner and the company")
        other = self.get(f"/v1/connect/github/flows/{doc['flow']}", token=KEYS.token(sub=COFOUNDER, scp=("lab:read", "ghosts:answer")))
        self.assertEqual(other[0], 404, "the flow is its owner's alone")
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55502", "state": state})
        self.assertEqual(status, 400)
        self.assertIn("already used", text)
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/github-app-installation"], {"value": "55501"})

    def test_a_poll_past_the_access_tokens_life_goes_on_with_the_renewed_one(self):
        """The connect is bound to the owner and the company, never to the
        access token that started it: Bromigos access tokens last fifteen
        minutes, and a person can take longer than what was left of one on
        GitHub's pages. The old token's poll is refused (logged as expired),
        the renewed token's poll of the same owner goes on, and the flow
        finishes."""
        clock = [time.time()]
        self.receiver.clock = lambda: clock[0]
        started_with = KEYS.token(scp=("openid", "lab:read", "ghosts:answer"), exp_in=180)
        status, doc, *_ = self.gh_start(token=started_with, base=LAN)
        self.assertEqual(status, 200, doc)
        clock[0] += 240                                     # past the token's life and the leeway
        self.now += 240
        status, refused, *_ = self.get(f"/v1/connect/github/flows/{doc['flow']}", token=started_with)
        self.assertEqual((status, refused["error"]["code"]), (401, "sign_in_again"))
        self.assertIn({"event": "sign_in", "result": "refused", "why": "expired"}, self.logged)
        renewed = KEYS.token(scp=("openid", "lab:read", "ghosts:answer"), exp_in=3600, iat=int(clock[0]))
        status, flow, *_ = self.get(f"/v1/connect/github/flows/{doc['flow']}", token=renewed)
        self.assertEqual((status, flow["state"]), (200, "pending"), "the refusal changed nothing of the connect")
        status, headers, _text = self.create(doc)
        self.assertEqual(status, 303)
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers["Location"]).query))["state"]
        clock[0] += 600
        self.now += 600
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55501", "state": state})
        self.assertEqual(status, 200, text)
        later = KEYS.token(scp=("openid", "lab:read", "ghosts:answer"), exp_in=3600, iat=int(clock[0]))
        status, flow, *_ = self.get(f"/v1/connect/github/flows/{doc['flow']}", token=later)
        self.assertEqual((status, flow["state"]), (200, "done"), "ten minutes and more on GitHub's pages, and it finished")
        self.assertEqual(self.post("/v1/connect/github/reads", {"company": "bromigos"}, later)[0], 200)

    def held(self, installation, selection="all", app_id=4001):
        self.broker_held = (200, json.dumps({"business": "bromigos", "held": True, "alive": True, "app_id": app_id, "slug": "bromigos-lab-reader",
                                             "name": "bromigos lab reader", "installation": installation, "selection": selection,
                                             "installation_held": False, "calls": 2}).encode())

    def gone(self, why="github_404", app_id=3001):
        self.broker_held = (200, json.dumps({"business": "bromigos", "held": True, "alive": False, "gone": why, "app_id": app_id,
                                             "calls": 1}).encode())

    def held_entries(self, app_id="3001"):
        base = "secret/data/fleet/generated/bromigos/"
        self.stored.update({base + "github-app-id": {"value": app_id}, base + "github-app-key": {"value": "OLD KEY"}})

    def test_an_app_made_before_and_installed_is_resumed_never_created_again(self):
        """The owner's live run: Create worked, the install came back with no
        state of ours (started from the App's own page), so the id and key are
        stored and the installation isn't. The next run asks the broker, which
        finds the installation on GitHub; the receiver keeps it, create-only,
        and offers no Create."""
        self.held(55501)
        status, doc, *_ = self.gh_start(base=LAN)
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["status"], doc["state"], doc["selection"]), ("resumed", "done", "all"))
        self.assertNotIn("post_url", doc)
        self.assertNotIn("manifest", doc)
        self.assertEqual(doc["entries"], [{"name": "github-app-id", "state": "already"}, {"name": "github-app-key", "state": "already"},
                                          {"name": "github-app-installation", "state": "made"}])
        self.assertEqual(self.stored, {"secret/data/fleet/generated/bromigos/github-app-installation": {"value": "55501"}})
        self.assertEqual(self.helds, [("http://agent-broker.agent-broker.svc.cluster.local:8088/v1/github/held", f"Bearer {self.BELL}",
                                       {"business": "bromigos", "org": "bromigos-example"})])
        self.assertIn("installed on bromigos-example: the lab kept its installation", doc["words"])
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual(flow["state"], "done")
        self.assertEqual([b["events"][0]["payload"]["connection"] for _h, b in self.recorded], ["github"])
        # Again: the installation is there already, nothing changes.
        status, doc, *_ = self.gh_start()
        self.assertEqual((doc["status"], doc["entries"][2]["state"]), ("resumed", "already"))
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/github-app-installation"], {"value": "55501"})

    def test_an_app_made_before_and_not_installed_gets_its_install_page_with_a_state(self):
        self.held(None)
        status, doc, *_ = self.gh_start()
        self.assertEqual((status, doc["status"]), (200, "install"), doc)
        self.assertNotIn("post_url", doc)
        self.assertRegex(doc["install_url"], r"\Ahttps://github\.com/apps/bromigos-lab-reader/installations/new\?state=[A-Za-z0-9_-]{43}\Z")
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["install_url"]).query))["state"]
        self.assertEqual(self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]["state"], "installing")
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55502", "setup_action": "install", "state": state})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/github-app-installation"], {"value": "55502"})
        self.assertEqual(self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]["state"], "done")

    def test_when_github_cannot_be_asked_nothing_is_retired_and_nothing_starts(self):
        """A timeout, a network error, a 5xx or a rate limit, as the broker says it
        (503): never "gone". Nothing is retired, nothing is started, and the words
        say to try again."""
        self.held_entries()
        for reason in ("github_unreachable", "github_500", "github_502", "github_403", "github_429"):
            self.broker_held = (503, json.dumps({"error": "unavailable", "reason": reason}).encode())
            status, doc, *_ = self.gh_start()
            self.assertEqual((status, doc["error"]["code"]), (503, "github_unchecked"), reason)
            self.assertIn("couldn't check with GitHub", doc["error"]["message"])
            self.assertIn("Try again in a minute: `bromigos connect github --company bromigos`", doc["error"]["message"])
            self.assertIn({"event": "github_held", "result": "unknown", "company": "bromigos", "reason": reason}, self.logged)
        self.assertEqual([m for m, _p in self.vault_calls if m == "DELETE"], [], "nothing retired")
        self.assertEqual(len(self.stored), 2)
        self.assertEqual(self.receiver.github_states._flows, {}, "nothing started")
        # A broker's word that isn't GitHub's own "gone" is no "gone" either.
        self.broker_held = (200, json.dumps({"business": "bromigos", "held": True, "alive": False, "gone": "github_500", "app_id": 3001}).encode())
        self.assertEqual(self.gh_start()[1]["error"]["code"], "retire_unproven")
        self.assertEqual(len(self.stored), 2)

    def test_an_app_github_says_is_gone_is_retired_and_replaced_in_the_same_run(self):
        """The owner's 08:35 run: the lab held the id and key of an App deleted on
        GitHub. GitHub's own 404 (or 401) to its signed JWT, or a key that can't
        sign: the three entries are destroyed (metadata, every version, never
        read), the retire is recorded, and Create follows in the same run; the
        new App's entries are made create-only."""
        for why in ("github_404", "github_401"):
            self.stored.clear()
            self.receiver.github_stored.clear()
            self.held_entries()
            self.gone(why)
            status, doc, *_ = self.gh_start(base=LAN)
            self.assertEqual((status, doc["status"]), (200, "started"), doc)
            self.assertEqual(doc["retired"], {"app_id": 3001, "why": why})
            self.assertIn("is gone from GitHub, so the lab retired it and makes a new one now", doc["words"])
            self.assertEqual(self.stored, {}, "the three entries are gone")
            retire = [p for m, p in self.vault_calls if m == "DELETE"][-3:]
            self.assertEqual(retire, [f"secret/metadata/fleet/generated/bromigos/{n}" for n in C.GITHUB_ENTRIES])
            self.assertIn({"event": "github_retire", "result": "retired", "company": "bromigos", "app_id": 3001, "why": why}, self.logged)
        self.assertIn("replaced the GitHub App 3001 the lab held: GitHub says it's gone (github_401)", self.recorded[-1][1]["events"][0]["payload"]["words"])
        self.assertEqual(self.recorded[-1][1]["events"][0]["payload"]["action"], "retired")
        status, headers, _t = self.create(doc)
        self.assertEqual(status, 303)
        base = "secret/data/fleet/generated/bromigos/"
        self.assertEqual(self.stored[base + "github-app-id"], {"value": str(4000 + self.github_apps.made)}, "the new App, create-only")
        self.assertNotIn("OLD KEY", json.dumps(self.stored))
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers["Location"]).query))["state"]
        self.assertEqual(self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55501", "state": state})[0], 200)

    def test_a_copy_the_lab_cannot_read_retires_nothing_and_starts_nothing(self):
        """The broker's three local causes (an id that isn't a number, a key that
        isn't RSA, a key that can't sign: a half-synced or cut file): `checked:
        false`. Nothing is retired, nothing is started, the reason is logged, and
        the words say the lab's operator looks at it."""
        self.held_entries()
        for reason in ("app_files", "app_key_not_rsa", "app_key"):
            self.broker_held = (200, json.dumps({"business": "bromigos", "held": True, "checked": False, "unreadable": reason,
                                                 "app_id": 3001, "calls": 0}).encode())
            status, doc, *_ = self.gh_start()
            self.assertEqual((status, doc["error"]["code"]), (503, "app_unreadable"), reason)
            self.assertIn("can't be read, so nothing was checked with GitHub, retired or started. The lab's operator looks", doc["error"]["message"])
            self.assertIn({"event": "github_start", "result": "app_unreadable", "company": "bromigos", "reason": reason}, self.logged)
        self.assertEqual([m for m, _p in self.vault_calls if m == "DELETE"], [], "nothing retired")
        self.assertEqual(len(self.stored), 2)
        self.assertEqual(self.receiver.github_states._flows, {}, "nothing started")

    def test_a_gone_that_isnt_githubs_own_answer_retires_nothing(self):
        """The receiver checks for itself: only github_404 and github_401 are
        "gone", whatever a broker says, now or later."""
        self.held_entries()
        for gone in ("app_key", "app_files", "github_500", "github_403", "deleted", ""):
            self.gone(gone)
            status, doc, *_ = self.gh_start()
            self.assertEqual((status, doc["error"]["code"]), (503, "retire_unproven"), gone)
            self.assertIn({"event": "github_retire", "result": "refused", "company": "bromigos", "reason": "not_githubs_answer", "gone": gone},
                          self.logged)
        self.assertEqual([m for m, _p in self.vault_calls if m == "DELETE"], [])
        self.assertEqual(len(self.stored), 2)
        self.assertEqual(self.receiver.github_states._flows, {})
        with self.assertRaises(C.Refused):
            self.receiver._github_retire("bromigos", C.Caller("x", "", "A founder", "person"), "cli", {"held": True, "gone": "app_key"})
        self.assertEqual(len(self.stored), 2)

    def test_while_the_lab_picks_the_new_app_up_nothing_is_retired_or_made_again(self):
        """Right after a replace, the broker still holds the gone App for a few
        minutes: a run then never retires the new App's entries, and never offers
        Create (which could only end on a refusal page)."""
        self.held_entries()
        self.gone()
        status, doc, *_ = self.gh_start()
        self.create(doc)
        made = self.stored["secret/data/fleet/generated/bromigos/github-app-id"]
        status, again, *_ = self.gh_start()
        self.assertEqual((status, again["error"]["code"]), (409, "picking_up"))
        self.assertIn("run `bromigos connect github --company bromigos` again in about", again["error"]["message"])
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/github-app-id"], made, "never retired")
        self.broker_held = (200, b'{"business":"bromigos","held":false,"calls":0}')
        self.assertEqual(self.gh_start()[0], 409, "nor while the broker holds nothing yet")
        # Once the broker holds the new App, the run resumes it.
        self.held(None, app_id=int(made["value"]))
        self.assertEqual(self.gh_start()[1]["status"], "install")
        # And after the pickup window, a gone App is gone again.
        self.now += C.GITHUB_PICKUP_SECONDS + 1
        self.gone(app_id=3001)
        self.assertEqual(self.gh_start()[1]["status"], "started")

    def test_abandoned_after_the_retire_the_next_run_starts_clean(self):
        """The retire and the Create are one run; if the Create is abandoned (the
        tab closed, the hour ran out), nothing is held, never a third state: the
        next run goes straight to Create, whether the broker's copy still holds
        the gone App or holds nothing."""
        self.held_entries()
        self.gone()
        status, doc, *_ = self.gh_start()
        self.assertEqual((doc["status"], self.stored), ("started", {}))
        self.now += C.GITHUB_FLOW_SECONDS + 1            # abandoned: the hour ran out
        status, doc, *_ = self.gh_start()
        self.assertEqual((status, doc["status"], doc["retired"]), (200, "started", {"app_id": 3001, "why": "github_404"}),
                         "the broker's copy still held the gone App: retired again (nothing there), Create again")
        self.assertEqual(self.stored, {})
        self.broker_held = (200, b'{"business":"bromigos","held":false,"calls":0}')
        status, doc, *_ = self.gh_start()
        self.assertEqual((status, doc["status"]), (200, "started"))
        self.assertNotIn("retired", doc)
        status, _h, _t = self.create(doc)
        self.assertEqual(status, 303, "and the new App is kept")

    def test_a_policy_without_the_retire_stanza_is_said_and_nothing_starts(self):
        self.held_entries()
        self.gone()
        self.retire_policy = False
        status, doc, *_ = self.gh_start()
        self.assertEqual((status, doc["error"]["code"]), (503, "retire_refused"))
        self.assertIn("applies the receiver's secret-store policy", doc["error"]["message"])
        self.assertEqual(self.receiver.github_states._flows, {})

    def test_the_already_page_names_the_one_command(self):
        """When a refusal can still happen (a receiver restarted while the lab was
        picking a new App up), its page names the command that goes on."""
        self.held_entries()
        status, doc, *_ = self.gh_start()
        _s, _h, text = self.create(doc)
        self.assertIn("Run `bromigos connect github --company bromigos` again in ten minutes", text)
        self.assertNotIn("Replacing the stored one means deleting its three entries first", text)

    def test_every_refused_return_is_logged_with_its_reason(self):
        """Never silent: a state unknown, used or expired, and an install that came
        back with no state (started from the App's own GitHub page)."""
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55501", "setup_action": "install"})
        self.assertEqual(status, 400)
        self.assertIn("the lab finds the installation on GitHub and keeps it", text)
        self.assertIn({"event": "github_callback", "step": "installed", "result": "refused", "reason": "state_unknown", "state_given": False,
                       "setup_action": "install"}, self.logged)
        self.browser(C.GITHUB_CREATED_PATH, {"code": "v1.abcdefgh12345678", "state": "x" * 43})
        self.assertIn({"event": "github_callback", "step": "created", "result": "refused", "reason": "state_unknown", "state_given": True},
                      self.logged)
        status, doc, *_ = self.gh_start()
        first = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        self.create(doc)
        self.browser(C.GITHUB_CREATED_PATH, {"code": "v1.abcdefgh12345678", "state": first})
        self.assertEqual([l["reason"] for l in self.logged if l.get("event") == "github_callback"], ["state_unknown", "state_unknown", "state_used"])
        self.receiver.github_stored.clear()
        status, doc, *_ = self.gh_start()
        self.now += C.GITHUB_FLOW_SECONDS + 1
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        self.browser(C.GITHUB_CREATED_PATH, {"code": "v1.abcdefgh12345678", "state": state})
        self.assertEqual([l["reason"] for l in self.logged if l.get("event") == "github_callback"][-1], "state_expired")

    def test_check_writes_nothing_and_issues_no_state(self):
        status, doc, *_ = self.gh_start(check=True)
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["entries"], [{"name": n, "state": "would_make"} for n in C.GITHUB_ENTRIES])
        self.assertNotIn("post_url", doc)
        self.assertEqual(self.stored, {})
        self.assertEqual({p for _m, p in self.vault_calls}, {"sys/capabilities-self"})
        self.policy = False
        status, doc, *_ = self.gh_start(check=True)
        self.assertEqual([e["state"] for e in doc["entries"]], ["failed"] * 3)

    def test_only_an_owner_of_that_company_and_only_their_own_connect(self):
        self.assertEqual(self.gh_start(token=KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        self.assertEqual(self.gh_start(token=KEYS.token(sub=OUTSIDER, scp=("lab:read", "ghosts:answer")))[0], 404)
        self.assertEqual(self.gh_start(token=KEYS.token(scp=("lab:read",)))[0], 403, "a reading token never connects")
        self.assertEqual(self.receiver.handle("POST", "/v1/connect/github/start", {}, "192.0.2.5", b'{"company": "bromigos"}')[0], 401)
        status, doc, *_ = self.gh_start()
        other = self.get(f"/v1/connect/github/flows/{doc['flow']}", token=KEYS.token(sub=COFOUNDER, scp=("lab:read", "ghosts:answer")))
        self.assertEqual(other[0], 404, "another owner doesn't see this owner's connect")
        self.assertEqual(self.post("/v1/connect/github/reads", {"company": "bromigos"}, KEYS.token(sub=MEMBER, scp=("lab:read", "ghosts:answer")))[0], 403)
        for body in ({"company": "bromigos", "check": "yes"}, {"company": "bromigos", "extra": 1}, {}):
            self.assertEqual(self.post("/v1/connect/github/start", body)[0], 400, body)

    def test_what_it_can_read_comes_from_the_companys_broker(self):
        status, doc, *_ = self.post("/v1/connect/github/reads", {"company": "bromigos"})
        self.assertEqual((status, doc["listed"], doc["why"]), (200, False, "no_app"))
        self.assertIn("up to about 10 minutes", doc["words"])
        self.broker_listing = (200, json.dumps({"business": "bromigos", "repositories": ["app", "docs"], "missing": ["site"], "compared": True,
                                                "permissions": {"contents": "read", "metadata": "read"}, "calls": 3, "token": "ghs_x",
                                                "selection": "all", "control": "agents", "control_work": False, "control_readable": True,
                                                "to_tick": ["app", "site", "../x"]}).encode())
        status, doc, *_ = self.post("/v1/connect/github/reads", {"company": "bromigos"})
        self.assertEqual(doc, {"schema": 1, "company": "bromigos", "listed": True, "repositories": ["app", "docs"], "missing": ["site"],
                               "compared": True, "permissions": {"contents": "read", "metadata": "read"}, "selection": "all",
                               "control": "agents", "control_work": False, "control_readable": True, "to_tick": ["app", "site"]},
                         "names, permissions and what the owners' warnings need, nothing else")

    def test_settings_hold_the_organisation_and_site(self):
        base = {"public_base": PUBLIC, "vault": {"addr": "http://vault.test:8200", "auth": {"token_file": "/x"}},
                "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}}
        ok = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": {"org": "Example-Co", "site": "https://example.com",
                                                                                         "app_name": "Example lab reader"}}})), self.store)
        self.assertEqual(ok.github["bromigos"], C.GitHubSite("Example-Co", "https://example.com", "Example lab reader",
                                                             schedule_name="bromigos scheduled jobs", merge_queue_name="bromigos merge queue"))
        self.assertEqual(ok.bases(), (PUBLIC,), "no public_bases: public_base alone")
        both = C.parse_settings(json.dumps(dict(base, public_bases=[LAN, PUBLIC], businesses={})), self.store)
        self.assertEqual(both.bases(), (PUBLIC, LAN), "public_base first, each once")
        for bad in ("https://x.example", ["http://x.example"], ["https://x.example/path"], [7], ["https://x.example"] * 9):
            with self.assertRaises(S.ConfigError, msg=bad):
                C.parse_settings(json.dumps(dict(base, public_bases=bad, businesses={})), self.store)
        for bad in ({"org": "x"}, {"org": "-x", "site": "https://example.com"}, {"org": "x", "site": "http://example.com"},
                    {"org": "x", "site": "https://example.com", "app_name": "y" * 35}, {"org": "x", "site": "https://example.com", "more": 1}):
            with self.assertRaises(S.ConfigError, msg=bad):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": bad}})), self.store)

    def test_a_persons_own_account_gets_its_own_apps_pages(self):
        """The personal space's control repository is on its owner's account (`account: user`):
        GitHub's App pages are the account's own settings, never an organisation's."""
        base = {"public_base": PUBLIC, "vault": {"addr": "http://vault.test:8200", "auth": {"token_file": "/x"}},
                "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}}
        gh = {"org": "pat-example", "site": "https://example.com", "account": "user", "events_hook": "https://events.example.com/in/bromigos/github"}
        site = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": gh}})), self.store).github["bromigos"]
        self.assertTrue(site.user)
        self.assertEqual(site.apps_new("s1"), "https://github.com/settings/apps/new?state=s1")
        self.assertEqual(site.app_page("pat-lab-events", "permissions"), "https://github.com/settings/apps/pat-lab-events/permissions")
        self.assertEqual(site.installation_page(77), "https://github.com/settings/installations/77")
        org = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": dict(gh, account="organization")}})), self.store).github["bromigos"]
        self.assertFalse(org.user)
        self.assertEqual(org.apps_new("s1"), "https://github.com/organizations/pat-example/settings/apps/new?state=s1")
        self.assertEqual(org.installation_page(77), "https://github.com/organizations/pat-example/settings/installations/77")
        for bad in (dict(gh, account="team"), dict(gh, lab_pins_repository="lab-infra")):
            with self.assertRaises(S.ConfigError, msg=bad):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": bad}})), self.store)


@unittest.skipUnless(VAULT and ROOT, "SESSIONS_TEST_VAULT_ADDR and SESSIONS_TEST_VAULT_TOKEN are not set")
class WithVault(Harness):
    """The whole connect against the real dev Vault, with the receiver's token
    holding exactly the lab's policy."""

    @classmethod
    def setUpClass(cls):
        with open(POLICY, encoding="utf-8") as handle:
            policy = handle.read()
        cls.root = lambda self_, method, path, body=None: C._http(method, f"{VAULT}/v1/{path}", {"X-Vault-Token": ROOT, "Content-Type": "application/json"},
                                                                  json.dumps(body).encode() if body is not None else None)
        status, _ = cls.root(None, "PUT", "sys/policies/acl/connections-receiver", {"policy": policy})
        assert status in (200, 204), status
        status, raw = cls.root(None, "POST", "auth/token/create", {"policies": ["connections-receiver"], "ttl": "15m", "no_default_policy": True})
        assert status == 200, raw
        cls.vault_token = json.loads(raw)["auth"]["client_token"]

    def read(self, path):
        status, raw = self.root("GET", f"secret/data/{path}")
        return json.loads(raw)["data"]["data"] if status == 200 else None

    def as_receiver(self, method, path, body=None):
        kind = "application/merge-patch+json" if method == "PATCH" else "application/json"
        return C._http(method, f"{VAULT}/v1/{path}", {"X-Vault-Token": self.vault_token, "Content-Type": kind},
                       json.dumps(body).encode() if body is not None else None)[0]

    def test_a_token_a_client_and_the_stop_land_where_the_broker_reads_them(self):
        studio = {"company": "bromigos", "connection": "studio", "token": "pat_" + "y" * 30, "project_id": "proj_drafts-1", "surface": "cli"}
        status, doc, *_ = self.post("/v1/connect/tools/store", studio)
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["row"], doc["synced_within_s"]), ("tool.studio", C.SYNC_SECONDS))
        self.assertEqual(self.read("fleet/admin/bromigos-studio"), {"token": studio["token"], "project_id": "proj_drafts-1"})
        self.assertNotIn(studio["token"], json.dumps(doc))
        self.assertEqual([s["field"] for s in doc["stored"]], ["token", "project_id"])
        status, doc, *_ = self.post("/v1/connect/tools/store", {"company": "bromigos", "client_id": "admin-client", "client_secret": "z" * 24})
        self.assertEqual((status, doc["row"]), (200, "admin"))
        self.assertEqual(self.read("fleet/admin/bromigos"), {"client_id": "admin-client", "client_secret": "z" * 24})
        status, doc, *_ = self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": True})
        self.assertEqual((status, doc["status"], doc["row"]), (200, "stored", "switches"))
        self.assertIn("acts_stop", self.read("fleet/admin/bromigos-stop"))
        status, doc, *_ = self.post("/v1/connect/acts/stop", {"company": "bromigos", "stopped": False})
        self.assertEqual((status, doc["status"]), (200, "lifted"))
        self.assertIsNone(self.read("fleet/admin/bromigos-stop"))
        # every change is on the business's record, with no value in it
        actions = [(b["events"][0]["payload"]["connection"], b["events"][0]["payload"]["action"]) for _h, b in self.recorded]
        self.assertEqual(actions, [("tool.studio", "connected"), ("admin", "connected"), ("switches", "changed"), ("switches", "changed")])
        self.assertNotIn(studio["token"], json.dumps(self.recorded))

    def test_company_setup_makes_each_once_and_the_policy_is_create_only(self):
        """Company setup against the real Vault, with the receiver's token on
        exactly the lab's policy: a new entry is made; the second write is
        refused by Vault, and reads as `already`; the receiver may not read,
        update, patch, list or destroy it; the path is exactly two segments
        below generated/."""
        for name in ("session-key", "webhook_secret"):       # a test before this one (a subclass) made them
            self.root("DELETE", f"secret/metadata/fleet/generated/bromigos/{name}")
        status, doc, *_ = self.post("/v1/connect/company/setup", {"company": "bromigos"})
        self.assertEqual(status, 200, doc)
        self.assertEqual([r["state"] for r in doc["secrets"]], ["made", "made"])
        key = self.read("fleet/generated/bromigos/session-key")
        self.assertRegex(key["value"], r"\A[0-9a-f]{64}\Z")
        self.assertNotIn(key["value"], json.dumps(doc))
        status, again, *_ = self.post("/v1/connect/company/setup", {"company": "bromigos"})
        self.assertEqual([r["state"] for r in again["secrets"]], ["already", "already"])
        self.assertEqual(self.read("fleet/generated/bromigos/session-key"), key, "never changed")
        status, check, *_ = self.post("/v1/connect/company/setup", {"company": "bromigos", "check": True})
        self.assertEqual([r["state"] for r in check["secrets"]], ["would_make", "would_make"])
        made = "secret/data/fleet/generated/bromigos/session-key"
        # The second write itself, as Vault answers it: 403 (an update the policy lacks), not the check-and-set's 400.
        self.assertEqual(self.as_receiver("POST", made, {"options": {"cas": 0}, "data": {"value": "x"}}), 403)
        self.assertEqual(self.as_receiver("POST", made, {"data": {"value": "x"}}), 403, "an update")
        self.assertEqual(self.as_receiver("GET", made), 403, "a read")
        self.assertEqual(self.as_receiver("PATCH", made, {"data": {"value": "x"}}), 403, "a patch")
        self.assertEqual(self.as_receiver("LIST", "secret/metadata/fleet/generated/bromigos"), 403, "a list")
        self.assertEqual(self.as_receiver("DELETE", "secret/metadata/fleet/generated/bromigos/session-key"), 403, "destroying it")
        self.assertEqual(self.as_receiver("DELETE", made), 403, "deleting it")
        for path in ("generated/bromigos/a/b", "generated/bromigos", "generated/bromigos/a/b/c", "generatedx/bromigos/a"):
            self.assertEqual(self.as_receiver("POST", f"secret/data/fleet/{path}", {"options": {"cas": 0}, "data": {"value": "x"}}), 403, path)
        # `+`: every company's prefix, one segment each; the receiver's own code
        # writes only a company of its settings, for an owner of it.
        fresh = f"k-{secrets.token_hex(4)}"
        self.assertEqual(self.as_receiver("POST", f"secret/data/fleet/generated/other-co/{fresh}", {"options": {"cas": 0}, "data": {"value": "x"}}), 200)
        # As root (update allowed), the same write is the check-and-set's 400: also `already`.
        status, raw = self.root("POST", made, {"options": {"cas": 0}, "data": {"value": "x"}})
        self.assertEqual(status, 400)
        self.assertIn("check-and-set", C._vault_errors(raw))

    def test_the_egress_app_end_to_end_against_the_real_policy(self):
        """`bromigos connect github` against the real Vault with the
        receiver's token on exactly the lab's policy: each entry made once
        as it becomes known, field `value`; a second App is refused by Vault
        and not kept; check writes nothing; the receiver can't read one."""
        for name in C.GITHUB_ENTRIES:
            self.root("DELETE", f"secret/metadata/fleet/generated/bromigos/{name}")
        status, check, *_ = self.post("/v1/connect/github/start", {"company": "bromigos", "check": True})
        self.assertEqual([e["state"] for e in check["entries"]], ["would_make"] * 3, check)
        self.assertIsNone(self.read("fleet/generated/bromigos/github-app-id"), "check wrote nothing")
        status, doc, *_ = self.post("/v1/connect/github/start", {"company": "bromigos"})
        self.assertEqual(status, 200, doc)
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        code = self.github_apps.created(doc["manifest"], "bromigos-example")
        answer = self.receiver.handle("GET", f"{C.GITHUB_CREATED_PATH}?{urllib.parse.urlencode({'code': code, 'state': state})}", {}, "192.0.2.6", b"")
        self.assertEqual(answer.status, 303, b"".join(answer.chunks))
        self.assertEqual(self.read("fleet/generated/bromigos/github-app-id"), {"value": "4001"})
        pem = self.read("fleet/generated/bromigos/github-app-key")["value"]
        self.assertEqual(pem, self.github_apps.pem(1))
        install = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(answer.headers["Location"]).query))["state"]
        answer = self.receiver.handle("GET", f"{C.GITHUB_INSTALLED_PATH}?installation_id=55501&setup_action=install&state={install}", {}, "192.0.2.6", b"")
        self.assertEqual(answer.status, 200)
        self.assertEqual(self.read("fleet/generated/bromigos/github-app-installation"), {"value": "55501"})
        # Never another field: no client secret, no webhook secret, nothing but `value`.
        for name in C.GITHUB_ENTRIES:
            self.assertEqual(set(self.read(f"fleet/generated/bromigos/{name}")), {"value"})
        # A second App: Vault refuses its id (an update the policy lacks), so neither its id nor its key is kept.
        # (A receiver restarted while the lab picks the first one up: it doesn't remember storing it.)
        self.receiver.github_stored.clear()
        status, doc, *_ = self.post("/v1/connect/github/start", {"company": "bromigos"})
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))["state"]
        code = self.github_apps.created(doc["manifest"], "bromigos-example")
        answer = self.receiver.handle("GET", f"{C.GITHUB_CREATED_PATH}?{urllib.parse.urlencode({'code': code, 'state': state})}", {}, "192.0.2.6", b"")
        self.assertEqual(answer.status, 400)
        self.assertEqual(self.read("fleet/generated/bromigos/github-app-id"), {"value": "4001"}, "never changed")
        self.assertEqual(self.read("fleet/generated/bromigos/github-app-key")["value"], pem, "never changed")
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["error"], flow["entries"]), ("already", [{"name": "github-app-id", "state": "already"}]))
        self.assertEqual(self.as_receiver("GET", "secret/data/fleet/generated/bromigos/github-app-key"), 403, "never read back")
        status, check, *_ = self.post("/v1/connect/github/start", {"company": "bromigos", "check": True})
        self.assertEqual([e["state"] for e in check["entries"]], ["would_make"] * 3, "check can't tell made from missing")

    def test_connect_end_to_end(self):
        doc = self.start({"folders": ["1Customers"]})
        query, code = self.google.consent(doc["auth_url"])
        status, text = self.callback({"state": query["state"], "code": code})
        self.assertEqual(status, 200, text)
        self.assertIn("Connected as agents@bromigos.example", text)
        held = self.read("fleet/google/bromigos")
        self.assertEqual((held["client_id"], held["client_secret"], held["account"]), (WEB_ID, WEB_SECRET, "agents@bromigos.example"))
        self.assertTrue(held["refresh_token"].startswith("1//0g"))
        self.assertEqual(json.loads(held["customer_data"]), {"folders": ["1Customers"]})
        self.assertNotIn(held["refresh_token"], text)
        flow = self.get(f"/v1/connect/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["as_whom"]), ("done", "agents@bromigos.example"))
        self.assertNotIn(held["refresh_token"], json.dumps(flow))
        # The record: the store's connect writer, the business's session, no value.
        headers, body = self.recorded[-1]
        event = body["events"][0]
        self.assertEqual((headers["Session-Tenant"], event["type"], event["source"]["adapter"], event["payload"]["action"]),
                         ("bromigos", "connection.changed", "connect", "connected"))
        self.assertIn("connected Google Workspace as agents@bromigos.example", event["payload"]["words"])
        self.assertNotIn(held["refresh_token"], json.dumps(body))
        # The same state again: the code was used, the flow is finished.
        status, text = self.callback({"state": query["state"], "code": code})
        self.assertEqual(status, 400)

    def test_a_sign_in_with_mail_stores_nothing_new(self):
        """With mail: the same fields as ever, the mail marking inside
        `customer_data`; whether the mailbox is connected is Google's answer
        to the broker, never stored here."""
        doc = self.start(Mail.MARKING, mail=True)
        query, code = self.google.consent(doc["auth_url"])
        status, text = self.callback({"state": query["state"], "code": code})
        self.assertEqual(status, 200, text)
        held = self.read("fleet/google/bromigos")
        self.assertEqual(set(held), {"client_id", "client_secret", "refresh_token", "account", "connected_at", "customer_data"})
        self.assertEqual(json.loads(held["customer_data"]),
                         {"none": True, "mail": {"addresses": [], "domains": ["customer.example"], "labels": ["Customers/Acme"]}})
        self.assertIn("connected Google Workspace with mail as agents@bromigos.example", self.recorded[-1][1]["events"][0]["payload"]["words"])
        self.root("DELETE", "secret/metadata/fleet/google/bromigos")
        doc = self.start(Mail.MARKING, mail=True)
        query, code = self.google.consent(doc["auth_url"], scopes=C.GOOGLE_SCOPES)        # the Gmail boxes left unticked
        status, text = self.callback({"state": query["state"], "code": code})
        self.assertEqual(status, 400)
        self.assertIn("gmail.modify, gmail.settings.basic", text)
        self.assertIsNone(self.read("fleet/google/bromigos"))

    def test_the_same_code_twice_is_refused_by_google(self):
        doc = self.start()
        query, code = self.google.consent(doc["auth_url"])
        self.google.codes[code + "x"] = None   # noise
        self.assertEqual(self.callback({"state": query["state"], "code": code})[0], 200)
        doc2 = self.start()
        query2, _ = self.google.consent(doc2["auth_url"])
        status, text = self.callback({"state": query2["state"], "code": code})          # the first code again
        self.assertEqual(status, 400)
        self.assertIn("one-time code", text)

    def test_a_left_out_permission_another_domain_or_a_time_limit_stores_nothing(self):
        cases = ({"scopes": ("openid", "email", "https://www.googleapis.com/auth/calendar")}, {"email": "me@example.com", "hd": ""}, {"limited": True})
        for case in cases:
            self.root("DELETE", "secret/metadata/fleet/google/bromigos")
            doc = self.start()
            query, code = self.google.consent(doc["auth_url"], **case)
            status, text = self.callback({"state": query["state"], "code": code})
            self.assertEqual(status, 400, case)
            self.assertIsNone(self.read("fleet/google/bromigos"), f"nothing stored for {case}")

    def test_the_apps_loopback_sign_in(self):
        who = {"sub": "uid-owner-0001", "matrix_user": "@nick:brodec.example", "device_id": "PHONE1"}
        status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "kind": "google", "customer_data": {"none": True},
                                                                 "redirect": "loopback", "who": who}, bridge=True)
        self.assertEqual(status, 200, doc)
        _q, code = self.google.consent(doc["auth_url"])
        status, done, *_ = self.post("/v1/connect/google/finish", {"state": doc["state"], "code": code, "who": who}, bridge=True)
        self.assertEqual((status, done["status"], done["account"]), (200, "connected", "agents@bromigos.example"), done)
        held = self.read("fleet/google/bromigos")
        self.assertEqual((held["client_id"], held["client_secret"]), (DESKTOP_ID, DESKTOP_SECRET), "the refresh token stays with the client that made it")
        self.assertNotIn(held["refresh_token"], json.dumps(done))
        again = self.post("/v1/connect/google/finish", {"state": doc["state"], "code": code, "who": who}, bridge=True)[1]
        self.assertEqual(again["error"]["code"], "state_used")
        # A wrong verifier can't happen through the lab (it holds it); a code for another redirect is Google's refusal.
        status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": {"none": True}, "redirect": "loopback",
                                                                 "who": who}, bridge=True)
        _q, code = self.google.consent(doc["auth_url"].replace(str(doc["redirect_port"]), "1"))
        bad = self.post("/v1/connect/google/finish", {"state": doc["state"], "code": code, "who": who}, bridge=True)[1]
        self.assertEqual(bad["error"]["code"], "exchange_failed")

    def test_the_clients_are_stored_and_only_their_ends_shown(self):
        status, doc, *_ = self.post("/v1/connect/google/clients", {"company": "bromigos", "web": {"client_id": WEB_ID, "client_secret": WEB_SECRET},
                                                                            "desktop": {"client_id": DESKTOP_ID, "client_secret": DESKTOP_SECRET}})
        self.assertEqual(status, 200, doc)
        self.assertNotIn(WEB_SECRET, json.dumps(doc))
        self.assertEqual(doc["stored"][0]["ends_in"], "••••" + WEB_SECRET[-4:])
        held = self.read("fleet/connect/bromigos/google-clients")
        self.assertEqual((held["web_client_secret"], held["desktop_client_id"]), (WEB_SECRET, DESKTOP_ID))

    def test_the_receivers_token_may_write_its_paths_and_nothing_else(self):
        """Vault's own answers to the lab's policy: write its connection
        entries, never read one, never list, never another path."""
        self.assertIn(self.as_receiver("POST", "secret/data/fleet/google/bromigos", {"data": {"x": "1"}}), (200, 204))
        self.assertEqual(self.as_receiver("GET", "secret/data/fleet/google/bromigos"), 403, "never read")
        self.assertEqual(self.as_receiver("LIST", "secret/metadata/fleet/google"), 403, "never list")
        self.assertEqual(self.as_receiver("GET", "secret/metadata/fleet/google/bromigos"), 403, "never metadata")
        self.assertEqual(self.as_receiver("POST", "secret/data/fleet/accounts/bromigos", {"data": {"claude_1": "x"}}), 403, "not a whole accounts entry")
        self.assertEqual(self.as_receiver("POST", "secret/data/fleet/sessions", {"data": {"x": "1"}}), 403)
        self.assertEqual(self.as_receiver("POST", "secret/data/fleet/google/other", {"data": {"x": "1"}}), 403, "another business")
        self.assertEqual(self.as_receiver("POST", "secret/" + "data/other/cloudflare", {"data": {"x": "1"}}), 403)
        self.assertIn(self.as_receiver("DELETE", "secret/data/fleet/google/bromigos"), (200, 204), "Disconnect")
        self.assertEqual(self.as_receiver("DELETE", "secret/metadata/fleet/google/bromigos"), 403, "never destroy history")


    def test_a_second_account_connects_beside_the_first(self):
        doc = self.start({"folders": ["1Own"]}, connection="nick", use="meeting")
        query, code = self.google.consent(doc["auth_url"], email="nick@bromigos.example")
        status, text = self.callback({"state": query["state"], "code": code})
        self.assertEqual(status, 200, text)
        held = self.read("fleet/google/bromigos/nick")
        self.assertEqual((held["account"], held["use"], json.loads(held["customer_data"])), ("nick@bromigos.example", "meeting", {"folders": ["1Own"]}))
        self.assertTrue(held["refresh_token"].startswith("1//0g"))
        event = self.recorded[-1][1]["events"][0]
        self.assertEqual((event["payload"]["connection"], event["payload"]["action"]), ("google.nick", "connected"))
        self.assertIn("connected Google Workspace (nick) as nick@bromigos.example", event["payload"]["words"])
        # Who may use it, changed from its row: one field, the sign-in untouched.
        status, doc, *_ = self.post("/v1/connect/google/use", {"company": "bromigos", "connection": "nick", "use": "all"})
        self.assertEqual((status, doc["use"]), (200, "all"), doc)
        after = self.read("fleet/google/bromigos/nick")
        self.assertEqual((after["use"], after["refresh_token"]), ("all", held["refresh_token"]))
        status, doc, *_ = self.post("/v1/connect/google/use", {"company": "bromigos", "connection": "nobody", "use": "all"})
        self.assertEqual((status, doc["error"]["code"]), (404, "not_connected"))
        self.assertIn("didn't happen: it isn't connected", self.recorded[-1][1]["events"][0]["payload"]["words"], "said on the record too")
        # Every patch is on the company's record, with who and from where; one that can't be recorded is not made.
        event = [b["events"][0] for _h, b in self.recorded if b["events"][0]["payload"]["connection"] == "google.nick"
                 and " let " in b["events"][0]["payload"]["words"]][-1]
        self.assertEqual((event["payload"]["connection"], event["payload"]["action"], event["actor"]["kind"]), ("google.nick", "changed", "person"))
        self.assertIn("from the cli", event["payload"]["words"])
        real = self.send
        self.send = lambda method, url, headers, body, timeout=15.0: (500, b"{}") if url.startswith("http://store.test") else real(method, url, headers, body, timeout)
        self.receiver.send = self.send
        status, doc, *_ = self.post("/v1/connect/google/use", {"company": "bromigos", "connection": "nick", "use": "meeting"})
        self.assertEqual((status, doc["error"]["code"]), (502, "not_recorded"))
        self.assertEqual(self.read("fleet/google/bromigos/nick")["use"], "all", "not recorded, not changed")
        self.receiver.send = real
        # The receiver patches `use` and nothing else: the marking and the sign-in change only with a fresh sign-in.
        for fields in ({"customer_data": '{"none":true}'}, {"use": "all", "account": "x@bromigos.example"}, {"refresh_token": "x"}, {"use": "everyone"}, {}):
            with self.assertRaises(C.VaultError) as refused:
                self.receiver.vault.patch("fleet/google/bromigos/nick", fields)
            self.assertEqual(refused.exception.reason, "field_not_patchable", fields)
        for path in ("fleet/google/bromigos", "fleet/accounts/bromigos", "fleet/google/bromigos/nick/x"):
            with self.assertRaises(C.VaultError):
                self.receiver.vault.patch(path, {"use": "all"})
        # Replaced, after the founder said yes on their surface.
        doc = self.start({"none": True}, connection="nick", replace=True)
        query, code = self.google.consent(doc["auth_url"], email="nick@bromigos.example")
        self.assertEqual(self.callback({"state": query["state"], "code": code})[0], 200)
        self.assertIn("replacing the earlier sign-in", self.recorded[-1][1]["events"][0]["payload"]["words"])
        self.assertEqual(self.read("fleet/google/bromigos/nick")["use"], "all", "a replacement says who may use it again: every agent by default")
        # Removed: its entry's latest version deleted, the default untouched.
        self.root("POST", "secret/data/fleet/google/bromigos", {"data": {"account": "agents@bromigos.example"}})
        status, doc, *_ = self.post("/v1/connect/google/remove", {"company": "bromigos", "connection": "nick"})
        self.assertEqual((status, doc["connection"]), (200, "google.nick"), doc)
        self.assertIsNone(self.read("fleet/google/bromigos/nick"))
        self.assertIsNotNone(self.read("fleet/google/bromigos"))
        self.assertEqual(self.recorded[-1][1]["events"][0]["payload"]["action"], "disconnected", "a word the store already takes")

    def test_one_name_below_the_business_and_no_further(self):
        """The `+` in the policy is one path segment: a founder's account of this
        business, never another business's, never deeper, never read."""
        self.assertIn(self.as_receiver("POST", "secret/data/fleet/google/bromigos/nick", {"data": {"x": "1"}}), (200, 204))
        self.assertIn(self.as_receiver("PATCH", "secret/data/fleet/google/bromigos/nick", {"data": {"use": "all"}}), (200, 204))
        self.assertEqual(self.as_receiver("GET", "secret/data/fleet/google/bromigos/nick"), 403, "never read")
        self.assertEqual(self.as_receiver("LIST", "secret/metadata/fleet/google/bromigos"), 403, "never list")
        for path in ("google/bromigos-x", "google/bromigos-x/nick", "google/other/nick", "google/bromigos/nick/deeper", "google/bromigosx"):
            self.assertEqual(self.as_receiver("POST", f"secret/data/fleet/{path}", {"data": {"x": "1"}}), 403, path)
        self.assertEqual(self.as_receiver("PATCH", "secret/data/fleet/google/bromigos", {"data": {"use": "all"}}), 403,
                         "the default account's entry is replaced whole, never patched")
        self.assertIn(self.as_receiver("DELETE", "secret/data/fleet/google/bromigos/nick"), (200, 204), "remove")
        self.assertEqual(self.as_receiver("DELETE", "secret/metadata/fleet/google/bromigos/nick"), 403, "never destroy history")

@unittest.skipUnless(VAULT and ROOT, "SESSIONS_TEST_VAULT_ADDR and SESSIONS_TEST_VAULT_TOKEN are not set")
class AndroidLater(WithVault):
    """`app_client: android`: the phone sends an Android server code for the
    web client; the lab redeems it with the web client, no redirect, no verifier."""

    app_client = "android"

    def test_the_apps_loopback_sign_in(self):
        who = {"sub": "uid-owner-0001", "matrix_user": "@nick:brodec.example", "device_id": "PHONE1"}
        status, doc, *_ = self.post("/v1/connect/google/start", {"company": "bromigos", "customer_data": {"none": True}, "redirect": "loopback",
                                                                 "who": who}, bridge=True)
        self.assertEqual(status, 200, doc)
        _q, code = self.google.consent("", server_code=True)
        status, done, *_ = self.post("/v1/connect/google/finish", {"state": doc["state"], "code": code, "who": who}, bridge=True)
        self.assertEqual(status, 200, done)
        self.assertEqual(self.read("fleet/google/bromigos")["client_id"], WEB_ID)



class EventsAppConnect(GitHubConnect):
    """`bromigos connect github --events` (docs/events.md, "The events App"):
    a second App whose webhook is active at the company's relay address,
    every permission read, its id, key, webhook secret and installation
    written create-only, and the company's relay key made if missing. No
    secret is ever said, logged or kept in the flow."""

    HOOK = "https://events.example.org/in/bromigos/github"

    def setUp(self):
        super().setUp()
        site = self.receiver.settings.github["bromigos"]
        self.receiver.settings.github["bromigos"] = dataclasses.replace(site, events_hook=self.HOOK, events_name="bromigos lab events")
        self.patched = []

    def send(self, method, url, headers, body, timeout=15.0):
        if url == GITHUB_API + "/app/hook/config":
            self.patched.append((method, headers.get("Authorization"), json.loads(body)))
            return 200, b'{"content_type":"json"}'
        return super().send(method, url, headers, body, timeout)

    def ev_start(self, check=False):
        return self.gh_start(check=check, events=True)

    def test_the_manifest_sends_events_to_the_relay_and_may_start_the_heartbeat(self):
        status, doc, *_ = self.ev_start()
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["kind"], "events")
        self.assertEqual(doc["manifest"], {
            "name": "bromigos lab events", "url": "https://bromigos.example", "public": False,
            "default_permissions": {"actions": "write", "checks": "read", "contents": "read", "issues": "read", "metadata": "read",
                                    "pull_requests": "read", "actions_variables": "read", "statuses": "read"},
            "default_events": ["check_suite", "issues", "pull_request", "release"],
            "hook_attributes": {"url": self.HOOK, "active": True},
            "redirect_url": PUBLIC + "/v1/connect/github/created", "setup_url": PUBLIC + "/v1/connect/github/installed"})
        self.assertEqual(self.stored, {}, "Start writes nothing")
        self.assertEqual(self.listings, [], "the egress App's checks are not asked")
        self.assertEqual([h[2] for h in self.helds], [{"business": "bromigos", "org": "bromigos-example", "kind": "events"}],
                         "the broker is asked whether it holds an events App")
        self.assertIn("the company's control repository too", doc["words"])

    def held_events(self, permissions, installation_permissions, installation=55502, events=None):
        doc = {"business": "bromigos", "held": True, "alive": True, "app_id": 4009, "slug": "bromigos-lab-events",
               "name": "bromigos lab events", "installation": installation, "selection": "selected",
               "installation_held": False, "calls": 2, "permissions": permissions, "installation_permissions": installation_permissions}
        if events is not None:
            doc["events"] = events
        self.broker_held = (200, json.dumps(doc).encode())

    def test_an_app_that_still_sends_every_ci_job_is_asked_to_drop_them(self):
        """An events App made with check_run and workflow_run (before
        2026-12-03): the owner gets its permissions page and unticks the two,
        with no approval on the installation. Missing permissions too: one
        page for both. Already narrowed, or a broker that can't say: as before."""
        granted = {"actions": "write", "checks": "read", "contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read",
                   "actions_variables": "read", "statuses": "read"}
        old = ["check_run", "check_suite", "issues", "pull_request", "release", "workflow_run"]
        self.held_events(granted, granted, events=old)
        status, doc, *_ = self.ev_start()
        self.assertEqual((status, doc["status"], doc["adds"], doc["drops"]), (200, "update", {}, ["check_run", "workflow_run"]), doc)
        self.assertEqual(doc["update_url"], "https://github.com/organizations/bromigos-example/settings/apps/bromigos-lab-events/permissions")
        self.assertIn("under Subscribe to events, untick Check run and Workflow run, and press Save changes", doc["words"])
        self.assertIn("GitHub asks no approval", doc["words"])
        self.assertEqual(self.stored, {})
        reads = {"actions": "read", "checks": "read", "contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read"}
        self.held_events(reads, reads, events=old)
        doc = self.ev_start()[1]
        self.assertEqual((doc["status"], doc["adds"], doc["drops"]), ("update", {"actions": "write", "actions_variables": "read", "statuses": "read"},
                                                                         ["check_run", "workflow_run"]))
        self.assertIn("Variables to Read-only and Commit statuses to Read-only. Under Subscribe to events on the same page, untick Check run and Workflow run. Press Save", doc["words"])
        for events in (["check_suite", "issues", "pull_request", "release"], None):
            self.held_events(granted, granted, events=events)
            self.assertEqual(self.ev_start()[1]["status"], "already", events)

    def test_an_app_made_before_is_asked_for_the_new_permissions_once(self):
        """An events App made before Actions write and Variables read were
        added: nothing is made; the owner gets the App's
        permissions page, then approves the change on the installation."""
        reads = {"actions": "read", "checks": "read", "contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read"}
        self.held_events(reads, reads)
        status, doc, *_ = self.ev_start()
        self.assertEqual((status, doc["status"], doc["kind"]), (200, "update", "events"), doc)
        self.assertEqual(doc["update_url"], "https://github.com/organizations/bromigos-example/settings/apps/bromigos-lab-events/permissions")
        self.assertEqual(doc["adds"], {"actions": "write", "actions_variables": "read", "statuses": "read"})
        self.assertIn("set Actions to Read and write, Variables to Read-only and Commit statuses to Read-only", doc["words"])
        self.assertIn("approve the new permissions on its installation", doc["words"])
        self.assertNotIn("post_url", doc)
        self.assertEqual(self.stored, {})
        # Saved on the App, not yet accepted on the installation: its page.
        granted = dict(reads, actions="write", actions_variables="read", statuses="read")
        self.held_events(granted, reads)
        status, doc, *_ = self.ev_start()
        self.assertEqual((doc["status"], doc["review_url"]), ("review", "https://github.com/organizations/bromigos-example/settings/installations/55502"))
        self.assertIn("Accept new permissions", doc["words"])
        # Both: there already, nothing to do.
        self.held_events(granted, granted)
        status, doc, *_ = self.ev_start()
        self.assertEqual(doc["status"], "already")
        self.assertIn("every permission it needs", doc["words"])
        # Not installed: said so.
        self.held_events(granted, {}, installation=None)
        self.assertIn("isn't installed", self.ev_start()[1]["words"])

    def test_an_app_without_commit_statuses_is_asked_for_that_alone(self):
        """control#2828: the shift controller's read token is the events App's,
        and the planner reads commit statuses. An App with everything else
        gets its permissions page for that one setting."""
        before = {"actions": "write", "checks": "read", "contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read",
                  "actions_variables": "read"}
        self.held_events(before, before)
        doc = self.ev_start()[1]
        self.assertEqual((doc["status"], doc["adds"]), ("update", {"statuses": "read"}), doc)
        self.assertIn("set Commit statuses to Read-only. Press Save changes", doc["words"])

    def test_a_broker_that_cant_say_goes_on_to_create(self):
        """A broker from before `kind` refuses it (400), or one that answers
        without the permissions: Start offers Create as before."""
        for held in ((400, b'{"error":"bad_request"}'),
                     (200, json.dumps({"business": "bromigos", "held": True, "alive": True, "app_id": 4009, "slug": "bromigos-lab-events",
                                       "installation": 55502}).encode())):
            self.broker_held = held
            status, doc, *_ = self.ev_start()
            self.assertEqual((status, doc["status"]), (200, "started"), doc)

    def test_create_then_install_stores_the_app_its_secret_and_the_relay_key(self):
        status, doc, *_ = self.ev_start()
        status, headers, _text = self.create(doc)
        self.assertEqual(status, 303, _text)
        base = "secret/data/fleet/generated/bromigos/"
        self.assertEqual(self.stored[base + "github-events-app-id"], {"value": "4001"})
        self.assertEqual(self.stored[base + "github-events-app-key"], {"value": self.github_apps.pem(1)})
        self.assertEqual(self.stored[base + "github-events-webhook-secret"], {"value": "ws_" + "w" * 30}, "GitHub's own secret")
        self.assertRegex(self.stored[base + "event-relay-key"]["value"], r"\A[0-9a-f]{64}\Z")
        self.assertNotIn(base + "github-app-id", self.stored, "the egress App's entries are untouched")
        self.assertEqual(self.patched, [], "GitHub gave a secret: nothing set")
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers["Location"]).query))["state"]
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55502", "setup_action": "install", "state": state})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.stored[base + "github-events-app-installation"], {"value": "55502"})
        self.assertIn("bromigos lab events is installed. GitHub now sends the company's events to the lab's relay", text)
        self.assertNotIn("what it can read", text)
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["kind"], [(e["name"], e["state"]) for e in flow["entries"]]),
                         ("done", "events", [(n, "made") for n in C.GITHUB_EVENTS_ENTRIES + (C.EVENT_RELAY_KEY,)]))
        relay_key = self.stored[base + "event-relay-key"]["value"]
        for kept in (self.said(), json.dumps(flow), json.dumps(doc), text):
            for secret in ("RSA PRIVATE", "BBBBBBBB", "cs_ccc", "ws_www", relay_key):
                self.assertNotIn(secret, kept)
        self.assertIn("for the lab's events", self.recorded[0][1]["events"][0]["payload"]["words"])

    def test_without_githubs_secret_the_lab_sets_its_own_with_the_apps_jwt(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()).decode("ascii")
        status, doc, *_ = self.ev_start()
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(doc["post_url"]).query))
        code = self.github_apps.created(doc["manifest"], "bromigos-example")
        self.github_apps.codes[code].update(webhook_secret=None, pem=pem)
        status, _h, text = self.browser(C.GITHUB_CREATED_PATH, {"code": code, "state": query["state"]})
        self.assertEqual(status, 303, text)
        ((method, auth, body),) = self.patched
        self.assertEqual((method, body["url"], body["content_type"]), ("PATCH", self.HOOK, "json"))
        self.assertTrue(auth.startswith("Bearer ey"))
        self.assertEqual(self.stored["secret/data/fleet/generated/bromigos/github-events-webhook-secret"], {"value": body["secret"]})
        self.assertNotIn(body["secret"], self.said())

    def test_refused_without_a_relay_address_or_for_an_app_that_could_write(self):
        status, doc, *_ = self.ev_start()
        status, _h, text = self.create(doc, permissions={"contents": "write", "metadata": "read"})
        self.assertEqual(status, 400)
        self.assertIn("aren't exactly the events App's", text)
        status, doc, *_ = self.ev_start()
        reads = {"actions": "read", "checks": "read", "contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read"}
        status, _h, text = self.create(doc, permissions=reads)
        self.assertEqual(status, 400, "an App made with the old manifest isn't kept as a new one")
        self.assertEqual(self.stored, {})
        self.receiver.settings.github["bromigos"] = dataclasses.replace(self.receiver.settings.github["bromigos"], events_hook="")
        status, doc, *_ = self.ev_start()
        self.assertEqual((status, doc["error"]["code"]), (409, "no_events_hook"))

    def test_check_names_each_entry_and_writes_nothing(self):
        status, doc, *_ = self.ev_start(check=True)
        self.assertEqual(status, 200, doc)
        self.assertEqual([e["name"] for e in doc["entries"]], list(C.GITHUB_EVENTS_ENTRIES) + [C.EVENT_RELAY_KEY])
        self.assertEqual({e["state"] for e in doc["entries"]}, {"would_make"})
        self.assertEqual(self.stored, {})

    def test_the_settings_name_the_companys_own_relay_address(self):
        base = json.loads(json.dumps({"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "mount": "secret", "auth": {"token_file": "/x"}},
                                      "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}}))
        good = {"org": "Example-Co", "site": "https://example.com", "events_hook": "https://events.example.org/in/bromigos/github"}
        self.assertEqual(C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": good}})), self.store).github["bromigos"].events_hook,
                         good["events_hook"])
        for hook in ("https://events.example.org/in/other/github", "http://events.example.org/in/bromigos/github", "https://x/in/bromigos/github/more"):
            with self.assertRaises(S.ConfigError):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": dict(good, events_hook=hook)}})), self.store)

class LabPinsAppConnect(GitHubConnect):
    """`bromigos connect github --lab-pins` (docs/lab-pins.md): the lab's pin
    bot's App, Contents and Pull requests: write and Metadata: read, no
    webhook, installed on the lab's infrastructure repository alone; its id,
    key and installation written create-only. No secret is ever said,
    logged or kept in the flow."""

    def setUp(self):
        super().setUp()
        site = self.receiver.settings.github["bromigos"]
        self.receiver.settings.github["bromigos"] = dataclasses.replace(site, lab_pins_repository="lab-infra", lab_pins_name="bromigos lab pins")

    def lp_start(self, check=False):
        return self.gh_start(check=check, lab_pins=True)

    def test_the_manifest_writes_only_contents_and_pull_requests(self):
        status, doc, *_ = self.lp_start()
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["kind"], doc["repository"], doc["status"]), ("lab-pins", "lab-infra", "started"))
        self.assertEqual(doc["manifest"], {
            "name": "bromigos lab pins", "url": "https://bromigos.example", "public": False,
            "default_permissions": {"contents": "write", "metadata": "read", "pull_requests": "write"}, "default_events": [],
            "hook_attributes": {"url": "https://bromigos.example", "active": False},
            "redirect_url": PUBLIC + "/v1/connect/github/created", "setup_url": PUBLIC + "/v1/connect/github/installed"})
        self.assertIn("then lab-infra alone", doc["words"])
        self.assertEqual(self.stored, {}, "Start writes nothing")
        self.assertEqual([h[2] for h in self.helds], [{"business": "bromigos", "org": "bromigos-example", "kind": "lab-pins"}])

    def test_create_then_install_stores_the_app_and_never_says_the_key(self):
        status, doc, *_ = self.lp_start()
        status, headers, text = self.create(doc)
        self.assertEqual(status, 303, text)
        base = "secret/data/fleet/generated/bromigos/"
        self.assertEqual(self.stored, {base + "github-lab-pins-app-id": {"value": "4001"}, base + "github-lab-pins-app-key": {"value": self.github_apps.pem(1)}})
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers["Location"]).query))["state"]
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55503", "setup_action": "install", "state": state})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.stored[base + "github-lab-pins-app-installation"], {"value": "55503"})
        self.assertIn("the pin bot's next round", text)
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["kind"], [(e["name"], e["state"]) for e in flow["entries"]]),
                         ("done", "lab-pins", [(n, "made") for n in C.GITHUB_LAB_PINS_ENTRIES]))
        for kept in (self.said(), json.dumps(flow), json.dumps(doc), text):
            for secret in ("RSA PRIVATE", "BBBBBBBB", "cs_ccc", "ws_www"):
                self.assertNotIn(secret, kept)
        self.assertNotIn(base + "github-app-id", self.stored, "the egress App's entries are untouched")
        self.assertIn("for the lab's pin bot", self.recorded[0][1]["events"][0]["payload"]["words"])

    def test_an_app_that_could_do_more_or_less_is_not_kept(self):
        for permissions in ({"contents": "write", "metadata": "read", "pull_requests": "write", "workflows": "write"},
                            {"contents": "read", "metadata": "read"}):
            status, doc, *_ = self.lp_start()
            status, _h, text = self.create(doc, permissions=permissions)
            self.assertEqual(status, 400)
            self.assertIn("aren't exactly Contents and Pull requests: write", text)
        self.assertEqual(self.stored, {})

    def test_held_installed_is_already_and_held_not_installed_is_its_install_page(self):
        held = {"business": "bromigos", "held": True, "alive": True, "app_id": 4011, "slug": "bromigos-lab-pins", "name": "bromigos lab pins",
                "installation": 55503, "selection": "selected", "installation_held": True, "calls": 2}
        self.broker_held = (200, json.dumps(held).encode())
        status, doc, *_ = self.lp_start()
        self.assertEqual((status, doc["status"]), (200, "already"))
        self.broker_held = (200, json.dumps(dict(held, installation=None)).encode())
        status, doc, *_ = self.lp_start()
        self.assertEqual(doc["status"], "install")
        self.assertRegex(doc["install_url"], r"\Ahttps://github\.com/apps/bromigos-lab-pins/installations/new\?state=[A-Za-z0-9_-]{43}\Z")
        self.assertEqual(self.stored, {})

    def test_refused_without_a_repository_or_with_events_and_check_writes_nothing(self):
        status, doc, *_ = self.lp_start(check=True)
        self.assertEqual([e["name"] for e in doc["entries"]], list(C.GITHUB_LAB_PINS_ENTRIES))
        self.assertEqual({e["state"] for e in doc["entries"]}, {"would_make"})
        self.assertEqual(self.stored, {})
        self.assertEqual(self.gh_start(events=True, lab_pins=True)[0], 400)
        self.receiver.settings.github["bromigos"] = dataclasses.replace(self.receiver.settings.github["bromigos"], lab_pins_repository="")
        status, doc, *_ = self.lp_start()
        self.assertEqual((status, doc["error"]["code"]), (409, "no_lab_pins_repository"))

    def test_the_settings_name_one_repository(self):
        base = {"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "mount": "secret", "auth": {"token_file": "/x"}},
                "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}}
        good = {"org": "Example-Co", "site": "https://example.com", "lab_pins_repository": "lab-infra"}
        site = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": good}})), self.store).github["bromigos"]
        self.assertEqual((site.lab_pins_repository, site.lab_pins_name), ("lab-infra", "bromigos lab pins"))
        for bad in ("a/b", "", "x" * 101):
            if bad == "":
                continue
            with self.assertRaises(S.ConfigError):
                C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": dict(good, lab_pins_repository=bad)}})), self.store)


class ScheduleAppConnect(GitHubConnect):
    """`bromigos connect github --schedule` (docs/schedules.md, "The scheduled
    jobs' own budget"): the scheduled jobs' App, with the permissions they
    mint today from the fleet's App and no others, no webhook, installed on
    the fleet's repositories; its id, key and installation written
    create-only. No secret is ever said, logged or kept in the flow."""

    def sc_start(self, check=False):
        return self.gh_start(check=check, schedule=True)

    def test_the_manifest_has_the_scheduled_jobs_permissions_and_no_webhook(self):
        status, doc, *_ = self.sc_start()
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["kind"], doc["status"], doc["to_tick"]), ("schedule", "started", []))
        self.assertEqual(doc["manifest"], {
            "name": "bromigos scheduled jobs", "url": "https://bromigos.example", "public": False,
            "default_permissions": {"actions": "write", "checks": "read", "contents": "read", "issues": "write", "metadata": "read",
                                    "pull_requests": "write", "statuses": "read"},
            "default_events": [], "hook_attributes": {"url": "https://bromigos.example", "active": False},
            "redirect_url": PUBLIC + "/v1/connect/github/created", "setup_url": PUBLIC + "/v1/connect/github/installed"})
        self.assertNotIn("write", {v for k, v in doc["permissions"].items() if k in ("contents", "checks", "statuses")})
        self.assertIn("the control repository and every work repository", doc["words"])
        self.assertEqual(self.stored, {}, "Start writes nothing")
        self.assertEqual([h[2] for h in self.helds], [{"business": "bromigos", "org": "bromigos-example", "kind": "schedule"}])

    def test_the_repositories_to_tick_come_from_the_egress_apps_listing(self):
        self.broker_listing = (200, json.dumps({"business": "bromigos", "repositories": ["app"], "missing": ["site"], "compared": True,
                                                "permissions": {"contents": "read", "metadata": "read"}, "selection": "selected",
                                                "control": "agents", "control_work": False, "control_readable": False,
                                                "to_tick": ["app", "site"]}).encode())
        status, doc, *_ = self.sc_start()
        self.assertEqual(doc["to_tick"], ["app", "site", "agents"])
        self.assertIn("Only select repositories, then app, site and agents", doc["words"])

    def test_create_then_install_stores_the_app_and_never_says_the_key(self):
        status, doc, *_ = self.sc_start()
        status, headers, text = self.create(doc)
        self.assertEqual(status, 303, text)
        base = "secret/data/fleet/generated/bromigos/"
        self.assertEqual(self.stored, {base + "github-schedule-app-id": {"value": "4001"},
                                       base + "github-schedule-app-key": {"value": self.github_apps.pem(1)}})
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers["Location"]).query))["state"]
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55504", "setup_action": "install", "state": state})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.stored[base + "github-schedule-app-installation"], {"value": "55504"})
        self.assertIn("spend their own GitHub allowance", text)
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["kind"], [(e["name"], e["state"]) for e in flow["entries"]]),
                         ("done", "schedule", [(n, "made") for n in C.GITHUB_SCHEDULE_ENTRIES]))
        for kept in (self.said(), json.dumps(flow), json.dumps(doc), text):
            for secret in ("RSA PRIVATE", "BBBBBBBB", "cs_ccc", "ws_www"):
                self.assertNotIn(secret, kept)
        self.assertNotIn(base + "github-app-id", self.stored, "the egress App's entries are untouched")
        self.assertIn("for the lab's scheduled jobs", self.recorded[0][1]["events"][0]["payload"]["words"])

    def test_an_app_that_could_do_more_or_less_is_not_kept(self):
        more = dict(C.GITHUB_SCHEDULE_PERMISSIONS, contents="write")
        less = {k: v for k, v in C.GITHUB_SCHEDULE_PERMISSIONS.items() if k != "actions"}
        for permissions in (more, less, dict(C.GITHUB_SCHEDULE_PERMISSIONS, administration="write")):
            status, doc, *_ = self.sc_start()
            status, _h, text = self.create(doc, permissions=permissions)
            self.assertEqual(status, 400)
            self.assertIn("aren't exactly the scheduled jobs'", text)
        self.assertEqual(self.stored, {})

    def test_held_installed_is_already_and_held_not_installed_is_its_install_page(self):
        held = {"business": "bromigos", "held": True, "alive": True, "app_id": 4021, "slug": "bromigos-scheduled-jobs",
                "name": "bromigos scheduled jobs", "installation": 55504, "selection": "selected", "installation_held": True, "calls": 2}
        self.broker_held = (200, json.dumps(held).encode())
        status, doc, *_ = self.sc_start()
        self.assertEqual((status, doc["status"]), (200, "already"))
        self.broker_held = (200, json.dumps(dict(held, installation=None)).encode())
        status, doc, *_ = self.sc_start()
        self.assertEqual(doc["status"], "install")
        self.assertRegex(doc["install_url"], r"\Ahttps://github\.com/apps/bromigos-scheduled-jobs/installations/new\?state=[A-Za-z0-9_-]{43}\Z")
        self.broker_held = (200, json.dumps(dict(held, alive=False)).encode())
        status, doc, *_ = self.sc_start()
        self.assertEqual((status, doc["error"]["code"]), (409, "schedule_app_unusable"))
        self.assertEqual(self.stored, {})

    def test_check_writes_nothing_and_one_kind_at_a_time(self):
        status, doc, *_ = self.sc_start(check=True)
        self.assertEqual([e["name"] for e in doc["entries"]], list(C.GITHUB_SCHEDULE_ENTRIES))
        self.assertEqual({e["state"] for e in doc["entries"]}, {"would_make"})
        self.assertEqual(self.stored, {})
        self.assertEqual(self.gh_start(events=True, schedule=True)[0], 400)
        self.assertEqual(self.gh_start(lab_pins=True, schedule=True)[0], 400)
        self.assertEqual(self.gh_start(schedule="yes")[0], 400)

    def test_the_settings_may_name_the_app(self):
        base = {"public_base": PUBLIC, "vault": {"addr": "http://127.0.0.1:9", "mount": "secret", "auth": {"token_file": "/x"}},
                "writer": {"url": "http://store.test:8091/v1/append", "token_file": "/x"}}
        good = {"org": "Example-Co", "site": "https://example.com"}
        site = C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": dict(good, schedule_name="Example jobs")}})),
                                self.store).github["bromigos"]
        self.assertEqual(site.schedule_name, "Example jobs")

        with self.assertRaises(S.ConfigError):
            C.parse_settings(json.dumps(dict(base, businesses={"bromigos": {"github": dict(good, schedule_name="x" * 35)}})), self.store)


class MergeQueueAppConnect(GitHubConnect):
    """`bromigos connect github --merge-queue` (docs/merge-queue.md; lab-infra
    helm/merge-queue): the merge queue's App by the scheduled jobs' flow
    (APP_KINDS), with what the queue does today and no more; its id, key and
    installation written create-only where the lab's chart reads them."""

    def mq_start(self, check=False):
        return self.gh_start(check=check, merge_queue=True)

    def test_the_manifest_has_the_queues_permissions_and_no_webhook(self):
        status, doc, *_ = self.mq_start()
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["kind"], doc["status"]), ("merge-queue", "started"))
        self.assertEqual(doc["manifest"], {
            "name": "bromigos merge queue", "url": "https://bromigos.example", "public": False,
            "default_permissions": {"actions": "write", "checks": "read", "contents": "write", "issues": "write", "metadata": "read",
                                    "pull_requests": "write", "statuses": "read"},
            "default_events": [], "hook_attributes": {"url": "https://bromigos.example", "active": False},
            "redirect_url": PUBLIC + "/v1/connect/github/created", "setup_url": PUBLIC + "/v1/connect/github/installed"})
        self.assertNotIn("administration", doc["permissions"])
        self.assertNotIn("workflows", doc["permissions"])
        self.assertIn("the repositories the merge queue serves", doc["words"])
        self.assertEqual(self.stored, {}, "Start writes nothing")
        self.assertEqual([h[2] for h in self.helds], [{"business": "bromigos", "org": "bromigos-example", "kind": "merge-queue"}])

    def test_create_then_install_stores_it_where_the_chart_reads_it(self):
        status, doc, *_ = self.mq_start()
        status, headers, text = self.create(doc, permissions=dict(C.GITHUB_MERGE_QUEUE_PERMISSIONS))
        self.assertEqual(status, 303, text)
        base = "secret/data/fleet/generated/bromigos/"
        self.assertEqual(self.stored, {base + "github-merge-queue-app-id": {"value": "4001"},
                                       base + "github-merge-queue-app-key": {"value": self.github_apps.pem(1)}})
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers["Location"]).query))["state"]
        status, _h, text = self.browser(C.GITHUB_INSTALLED_PATH, {"installation_id": "55505", "setup_action": "install", "state": state})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.stored[base + "github-merge-queue-app-installation"], {"value": "55505"})
        self.assertIn("the merge queue in the lab signs in with it", text)
        flow = self.get(f"/v1/connect/github/flows/{doc['flow']}")[1]
        self.assertEqual((flow["state"], flow["kind"], [(e["name"], e["state"]) for e in flow["entries"]]),
                         ("done", "merge-queue", [(n, "made") for n in C.GITHUB_MERGE_QUEUE_ENTRIES]))
        for kept in (self.said(), json.dumps(flow), json.dumps(doc), text):
            self.assertNotIn("RSA PRIVATE", kept)
        self.assertIn("for the lab's merge queue", self.recorded[0][1]["events"][0]["payload"]["words"])

    def test_the_scheduled_jobs_permissions_are_not_the_queues(self):
        status, doc, *_ = self.mq_start()
        status, _h, text = self.create(doc, permissions=dict(C.GITHUB_SCHEDULE_PERMISSIONS))
        self.assertEqual(status, 400)
        self.assertIn("aren't exactly the merge queue's", text)
        self.assertEqual(self.stored, {})

    def test_held_and_unusable_and_one_kind_at_a_time(self):
        held = {"business": "bromigos", "held": True, "alive": False, "app_id": 4021, "calls": 1}
        self.broker_held = (200, json.dumps(held).encode())
        status, doc, *_ = self.mq_start()
        self.assertEqual((status, doc["error"]["code"]), (409, "merge_queue_app_unusable"))
        self.assertIn("github-merge-queue-app-*", doc["error"]["message"])
        self.assertEqual(self.gh_start(schedule=True, merge_queue=True)[0], 400)
        self.assertEqual(self.gh_start(merge_queue="yes")[0], 400)

    def test_check_names_its_three_entries(self):
        status, doc, *_ = self.mq_start(check=True)
        self.assertEqual([e["name"] for e in doc["entries"]], list(C.GITHUB_MERGE_QUEUE_ENTRIES))
        self.assertIn("merge queue's App's 3 entries", doc["words"])


if __name__ == "__main__":
    unittest.main()
