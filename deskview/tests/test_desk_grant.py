"""VECTOR's desk in the BRODEC app (docs/sessions.md, "VECTOR's desk in the
app"; deskview.py): a desk grant the store signed opens a view-only sign-in
with no token behind it, or an owner's wheel as a grant of its own; each
grant once, five minutes at most, for this viewer and company only, and a
resolution's signature is never a grant. And the page's own sign-in, with
the Bromigos code on the website, kept by its refresh token until sign-out.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import threading
import time
import unittest
import http.server

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskview  # noqa: E402
import test_deskview as T  # noqa: E402

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:  # the view's one dependency (deskview/requirements.txt)
    Ed25519PrivateKey = None

KEY = Ed25519PrivateKey.generate() if Ed25519PrivateKey else None
RESOLUTION_DOMAIN = b"org.bromigos.sessions.resolution:v1\n"   # the store's (sessions.py)


def public(key) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return "ed25519:" + base64.b64encode(raw).decode()


def mint(kind="view", role="owner", tenant="bromigos", aud="desk-viewer", seconds=300, iat=None, domain=deskview.GRANT_DOMAIN, key=None, **more):
    iat = int(time.time()) if iat is None else iat
    body = {"v": 1, "aud": aud, "tenant": tenant, "kind": kind, "sub": f"sub-{role}", "role": role, "iat": iat, "exp": iat + seconds,
            "nonce": os.urandom(16).hex(), **more}
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    sig = "ed25519:" + base64.b64encode((key or KEY).sign(domain + raw)).decode()
    return {"grant": base64.urlsafe_b64encode(raw).decode().rstrip("="), "sig": sig}


class Keys(T.Store):
    """The store's /v1/keys (no token), beside the rest of its stand-in."""

    def do_GET(self):
        if self.path == "/v1/keys":
            return self._send(200, {"schema": 1, "resolution": [public(KEY)]})
        return super().do_GET()


class Auth(http.server.BaseHTTPRequestHandler):
    """The account's sign-in service: a device code, approved on the second
    poll; and a refresh token that renews an expired access token."""
    polls = 0

    def log_message(self, *_a):
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        form = dict(p.split("=", 1) for p in self.rfile.read(int(self.headers["Content-Length"])).decode().split("&"))
        if form.get("client_id") != "bromigos-cli":
            return self._send(401, {"error": "invalid_client"})
        if self.path == "/oauth2/device/auth":
            return self._send(200, {"device_code": "dev-code-1", "user_code": "WDJB-MJHT", "verification_uri": "https://auth.example/device",
                                    "verification_uri_complete": "https://auth.example/device?user_code=WDJB-MJHT", "expires_in": 600, "interval": 2})
        if self.path == "/oauth2/token" and form.get("grant_type") == "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Adevice_code":
            Auth.polls += 1
            if Auth.polls < 2:
                return self._send(400, {"error": "authorization_pending"})
            return self._send(200, {"access_token": EXPIRED_TOKEN, "refresh_token": "refresh-" + "r" * 30, "token_type": "bearer"})
        if self.path == "/oauth2/token" and form.get("grant_type") == "refresh_token" and form.get("refresh_token") == "refresh-" + "r" * 30:
            return self._send(200, {"access_token": T.MEMBER_TOKEN, "refresh_token": "refresh-" + "s" * 30})
        return self._send(400, {"error": "invalid_grant"})


EXPIRED_TOKEN = "expired-token-" + "e" * 30


class Expiring(Keys):
    """The store: the code sign-in's first token lasts for /v1/me only, then has expired."""

    def _who(self):
        token = (self.headers.get("Authorization") or "")[len("Bearer "):]
        if token == EXPIRED_TOKEN:
            return ("sub-member", "member") if self.path == "/v1/me" else None
        return super()._who()


@unittest.skipUnless(Ed25519PrivateKey, "the view checks with cryptography (deskview/requirements.txt)")
class GrantTest(T.ViewTest):
    @classmethod
    def setUpClass(cls):
        T.ViewTest.setUpClass.__func__(cls)
        cls.store.shutdown()
        cls.store = T.serve(Expiring)
        cls.auth = T.serve(Auth)
        cls.config.store = f"http://127.0.0.1:{cls.store.server_address[1]}"
        cls.config.auth_issuer = f"http://127.0.0.1:{cls.auth.server_address[1]}"

    def grant(self, minted):
        status, data, cookie = self.request("POST", "/api/grant", minted)
        return status, data, cookie.split(";")[0]

    def test_the_view_checks_ed25519_with_the_library(self):
        for n in range(5):
            key, message = Ed25519PrivateKey.generate(), os.urandom(n * 17)
            raw = base64.b64decode(public(key)[8:])
            signature = key.sign(message)
            self.assertTrue(deskview.ed25519_verify(raw, message, signature))
            self.assertFalse(deskview.ed25519_verify(raw, message + b"x", signature))
            self.assertFalse(deskview.ed25519_verify(raw, message, signature[:-1] + bytes([signature[-1] ^ 1])))

    def test_a_view_grant_opens_the_screen_alone(self):
        status, data, cookie = self.grant(mint("view", "member"))
        self.assertEqual((status, data["kind"]), (200, "view"), data)
        self.assertEqual(self.request("GET", "/api/me", cookie=cookie)[1]["kind"], "view")
        self.assertEqual(self.request("GET", "/api/desk", cookie=cookie)[0], 200)
        for method, path, body in (("GET", "/api/chat", None), ("POST", "/api/chat", {"text": "hi"}), ("GET", "/api/pages", None)):
            self.assertEqual(self.request(method, path, body, cookie=cookie)[0], 403, path)
        sock, head, _k = self.websocket(cookie, "view")
        self.assertIn("101", head.split("\r\n")[0])
        sock.close()
        _sock, head, _k = self.websocket(cookie, "control")
        self.assertIn("403", head.split("\r\n")[0], "a view grant is never the wheel, even an owner's")
        raw = open(os.path.join(self.state, "signins.json")).read()
        self.assertNotIn(cookie.split("=", 1)[1], raw)

    def test_the_wheel_is_its_own_grant_and_an_owners(self):
        _s, _d, owner_view = self.grant(mint("view", "owner"))
        _sock, head, _k = self.websocket(owner_view, "control")
        self.assertIn("403", head.split("\r\n")[0])
        status, data, wheel = self.grant(mint("wheel", "owner"))
        self.assertEqual((status, data["kind"]), (200, "wheel"))
        sock, head, _k = self.websocket(wheel, "control")
        self.assertIn("101", head.split("\r\n")[0])
        self.assertEqual(self.read_server_frame(sock)[1], b"RFB 003.008\nCONTROL")
        sock.close()
        self.assertEqual(self.grant(mint("wheel", "member"))[0], 403, "a member's wheel grant is never taken")

    def test_only_this_viewer_this_company_fresh_once_and_never_a_resolution(self):
        once = mint("view", "member")
        self.assertEqual(self.grant(once)[0], 200)
        self.assertEqual(self.grant(once)[0], 403, "each grant once")
        for bad in (mint(tenant="exampleco"), mint(aud="something-else"), mint(seconds=301 + 60, iat=int(time.time())),
                    mint(iat=int(time.time()) - 400, seconds=300), mint(kind="admin"),
                    mint(domain=RESOLUTION_DOMAIN), mint(key=Ed25519PrivateKey.generate())):
            self.assertEqual(self.grant(bad)[0], 403, bad)
        # A grant's signature never checks as a resolution's either: the two prefixes differ.
        good = mint()
        raw = base64.urlsafe_b64decode(good["grant"] + "=" * (-len(good["grant"]) % 4))
        self.assertFalse(deskview.ed25519_verify(base64.b64decode(public(KEY)[8:]), RESOLUTION_DOMAIN + raw, base64.b64decode(good["sig"][8:])))
        self.assertEqual(self.request("POST", "/api/grant", mint(), origin="https://evil.example")[0], 403, "from the view's own page only")
        # A zero signature: the library itself takes it under a small-order (all-zero) key, but the keys are the store's
        # from /v1/keys, so it is never a grant here.
        zero = dict(mint(), sig="ed25519:" + base64.b64encode(bytes(64)).decode())
        self.assertEqual(self.grant(zero)[0], 403)

    def test_the_code_on_the_website_signs_in_and_is_kept_by_its_refresh(self):
        Auth.polls = 0
        status, started, _c = self.request("POST", "/api/signin/code", {})
        self.assertEqual((status, started["user_code"], started["verification_uri"]), (200, "WDJB-MJHT", "https://auth.example/device"))
        self.assertNotIn("dev-code-1", json.dumps(started), "the device code stays in the view")
        status, data, _c = self.request("POST", "/api/signin/code/poll", {"flow": started["flow"]})
        self.assertEqual((status, data["state"]), (202, "pending"))
        status, data, cookie = self.request("POST", "/api/signin/code/poll", {"flow": started["flow"]})
        self.assertEqual((status, data["role"]), (200, "member"), data)
        cookie = cookie.split(";")[0]
        # The access token has expired by the next read: the refresh token renews it, once, and the read goes on.
        self.assertEqual(self.request("GET", "/api/pages", cookie=cookie)[0], 200)
        kept = json.load(open(os.path.join(self.state, "signins.json")))
        entry = kept[hashlib.sha256(cookie.split("=", 1)[1].encode()).hexdigest()]
        self.assertEqual((entry["token"], entry["refresh"]), (T.MEMBER_TOKEN, "refresh-" + "s" * 30), "renewed in place, rotated refresh kept")
        self.assertEqual(self.request("POST", "/api/signin/code/poll", {"flow": started["flow"]})[0], 410, "a code is used once")
        self.assertEqual(self.request("POST", "/api/signin/code/poll", {"flow": "nope"})[0], 410)


for _name in dir(T.ViewTest):
    if _name.startswith("test_") and _name not in GrantTest.__dict__:
        setattr(GrantTest, _name, None)


if __name__ == "__main__":
    unittest.main()
