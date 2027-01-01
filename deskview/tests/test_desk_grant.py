"""VECTOR's desk in the BRODEC app (docs/sessions.md, "VECTOR's desk in the
app"; deskview.py): a desk grant the store signed opens a view-only sign-in
with no token behind it, or an owner's wheel as a grant of its own; each
grant once, five minutes at most, for this viewer and company only, and a
resolution's signature is never a grant. And the page's own sign-in: the
account's redirect (authorization code with PKCE) in one click, or the
Bromigos code on the website, kept by its refresh token until sign-out.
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
import http.client
import http.server
import urllib.parse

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


def id_token(**claims) -> str:
    """An ID token's shape (the view reads its claims for the page alone, never trusts them)."""
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{part({'alg': 'RS256'})}.{part(claims)}.c2ln"


WEB_CLIENT = "bromigos-deskview"
WEB_REFRESH = "refresh-" + "w" * 30


class Auth(http.server.BaseHTTPRequestHandler):
    """The account's sign-in service: a device code, approved on the second
    poll; a refresh token that renews an expired access token; and the
    view's own client's authorization code, traded once for its PKCE
    verifier."""
    polls = 0
    challenge = ""          # the code_challenge the view sent to /oauth2/auth (the test reads it from the redirect)
    traded: list = []       # each authorization code traded
    refreshed_by: list = []  # the client of each refresh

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
        raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
        form = dict(p.split("=", 1) for p in raw.split("&"))
        plain = dict(urllib.parse.parse_qsl(raw))
        if plain.get("client_id") == WEB_CLIENT and self.path == "/oauth2/token":
            if plain.get("grant_type") == "refresh_token" and plain.get("refresh_token") == WEB_REFRESH:
                Auth.refreshed_by.append(plain["client_id"])
                return self._send(200, {"access_token": T.MEMBER_TOKEN, "refresh_token": WEB_REFRESH})
            if plain.get("grant_type") != "authorization_code" or plain.get("code") in Auth.traded:
                return self._send(400, {"error": "invalid_grant"})
            made = base64.urlsafe_b64encode(hashlib.sha256(plain.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
            if plain.get("code") != "code-" + "1" * 20 or made != Auth.challenge or plain.get("redirect_uri") != "https://desk.example/signin/callback":
                return self._send(400, {"error": "invalid_grant"})
            Auth.traded.append(plain["code"])
            return self._send(200, {"access_token": EXPIRED_TOKEN, "refresh_token": WEB_REFRESH, "token_type": "bearer",
                                    "id_token": id_token(sub="sub-member", preferred_username="nick")})
        if form.get("client_id") != "bromigos-cli":
            return self._send(401, {"error": "invalid_client"})
        if self.path == "/oauth2/device/auth":
            return self._send(200, {"device_code": "dev-code-1", "user_code": "WDJB-MJHT", "verification_uri": "https://auth.example/device",
                                    "verification_uri_complete": "https://auth.example/device?user_code=WDJB-MJHT", "expires_in": 600, "interval": 2})
        if self.path == "/oauth2/token" and form.get("grant_type") == "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Adevice_code":
            Auth.polls += 1
            if Auth.polls < 2:
                return self._send(400, {"error": "authorization_pending"})
            return self._send(200, {"access_token": EXPIRED_TOKEN, "refresh_token": "refresh-" + "r" * 30, "token_type": "bearer",
                                    "id_token": id_token(sub="sub-member", email="member@example.org")})
        if self.path == "/oauth2/token" and form.get("grant_type") == "refresh_token" and form.get("refresh_token") == "refresh-" + "r" * 30:
            Auth.refreshed_by.append(form["client_id"])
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
        cls.config.web_client = WEB_CLIENT

    def raw_get(self, path, cookie=""):
        """A GET with every Set-Cookie it answers (a redirect sign-in sets two)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        response = conn.getresponse()
        response.read()
        conn.close()
        return response.status, response.getheader("Location") or "", response.msg.get_all("Set-Cookie") or []

    def start_web(self, path="/signin/start"):
        status, where, cookies = self.raw_get(path)
        self.assertEqual(status, 303)
        asked = urllib.parse.urlsplit(where)
        query = dict(urllib.parse.parse_qsl(asked.query))
        Auth.challenge = query.get("code_challenge", "")
        return asked, query, cookies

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
        ticket = self.request("POST", "/api/wheel/ticket", {}, cookie=wheel)[1]["ticket"]
        sock, head, _k = self.websocket(wheel, f"control&ticket={ticket}")
        self.assertIn("101", head.split("\r\n")[0])
        self.assertEqual(self.read_server_frame(sock)[1], b"RFB 003.008\nCONTROL")
        sock.close()
        self.assertEqual(self.grant(mint("wheel", "member"))[0], 403, "a member's wheel grant is never taken")

    def test_only_this_viewer_this_company_fresh_once_and_never_a_resolution(self):
        once = mint("wheel", "owner")
        self.assertEqual(self.grant(once)[0], 200)
        self.assertEqual(self.grant(once)[0], 403, "a wheel link once")
        link = mint("view", "member", seconds=12 * 3600)
        self.assertEqual((self.grant(link)[0], self.grant(link)[0]), (200, 200), "a view link, opened again until it expires")
        for bad in (mint(tenant="northwind"), mint(aud="something-else"), mint("wheel", "owner", seconds=301 + 60, iat=int(time.time())),
                    mint("wheel", "owner", iat=int(time.time()) - 400, seconds=300), mint(kind="admin"),
                    mint("view", "member", seconds=deskview.VIEW_GRANT_MOST_SECONDS + 61),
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
        self.assertEqual((status, data["role"], data["name"]), (200, "member", "member@example.org"), data)
        cookie = cookie.split(";")[0]
        # The access token has expired by the next read: the refresh token renews it, once, and the read goes on.
        self.assertEqual(self.request("GET", "/api/pages", cookie=cookie)[0], 200)
        kept = json.load(open(os.path.join(self.state, "signins.json")))
        entry = kept[hashlib.sha256(cookie.split("=", 1)[1].encode()).hexdigest()]
        self.assertEqual((entry["token"], entry["refresh"]), (T.MEMBER_TOKEN, "refresh-" + "s" * 30), "renewed in place, rotated refresh kept")
        self.assertEqual(self.request("POST", "/api/signin/code/poll", {"flow": started["flow"]})[0], 410, "a code is used once")
        self.assertEqual(self.request("POST", "/api/signin/code/poll", {"flow": "nope"})[0], 410)


    def test_one_click_signs_in_through_the_accounts_redirect_with_pkce(self):
        """A browser signed in to Bromigos goes straight through: the account's authorization code, with PKCE S256,
        traded once by the view's own client, checked with the store, and the page says who signed in."""
        Auth.traded = []
        self.assertEqual(self.request("GET", "/api/signin/ways")[:2], (200, {"web": True, "code": True}), "asked before anyone signs in")
        asked, query, cookies = self.start_web()
        self.assertEqual(f"{asked.scheme}://{asked.netloc}{asked.path}", f"{self.config.auth_issuer}/oauth2/auth")
        self.assertEqual({k: query[k] for k in ("response_type", "client_id", "redirect_uri", "code_challenge_method")},
                         {"response_type": "code", "client_id": WEB_CLIENT, "redirect_uri": "https://desk.example/signin/callback",
                          "code_challenge_method": "S256"})
        self.assertIn("lab:read", query["scope"].split())
        self.assertRegex(query["code_challenge"], r"^[A-Za-z0-9_-]{43}$")
        self.assertNotIn("code_verifier", query, "the verifier stays in the view")
        flow = cookies[0].split(";")[0]
        self.assertEqual(flow, f"{deskview.FLOW_COOKIE}={query['state']}")
        self.assertIn("SameSite=Lax", cookies[0])
        self.assertIn("Path=/signin/callback", cookies[0])
        back = f"/signin/callback?code={'code-' + '1' * 20}&state={query['state']}"
        # Another browser (no flow cookie) is refused, and never spends this browser's sign-in.
        status, where, _c = self.raw_get(back)
        self.assertEqual((status, where), (303, "/?signin_error=expired"))
        status, where, cookies = self.raw_get(back, cookie=flow)
        self.assertEqual((status, where), (303, "/?signed_in=1"))
        session = next(c for c in cookies if c.startswith("deskview="))
        self.assertIn("SameSite=Strict", session)
        self.assertTrue(any(c.startswith(f"{deskview.FLOW_COOKIE}=;") and "Max-Age=0" in c for c in cookies), "the flow's cookie is cleared")
        session = session.split(";")[0]
        me = self.request("GET", "/api/me", cookie=session)[1]
        self.assertEqual((me["role"], me["name"], me["kind"]), ("member", "nick", "token"))
        # Its access token has expired by the next read: renewed with the view's own client, not the code's.
        Auth.refreshed_by = []
        self.assertEqual(self.request("GET", "/api/pages", cookie=session)[0], 200)
        self.assertEqual(Auth.refreshed_by, [WEB_CLIENT])
        # A code is traded once, and a used state is gone.
        self.assertEqual(self.raw_get(back, cookie=flow)[1], "/?signin_error=expired")

    def test_a_redirect_sign_in_that_is_declined_or_tampered_with_says_so(self):
        _a, query, cookies = self.start_web()
        flow = cookies[0].split(";")[0]
        self.assertEqual(self.raw_get(f"/signin/callback?error=access_denied&state={query['state']}", cookie=flow)[1], "/?signin_error=declined")
        _a, query, cookies = self.start_web()
        flow = cookies[0].split(";")[0]
        self.assertEqual(self.raw_get(f"/signin/callback?code=code-{'9' * 20}&state={query['state']}", cookie=flow)[1], "/?signin_error=refused",
                         "the account refuses a code it did not make")
        _a, query, cookies = self.start_web()
        self.assertEqual(self.raw_get(f"/signin/callback?code=code-{'1' * 20}&state={query['state']}", cookie=f"{deskview.FLOW_COOKIE}=another")[1],
                         "/?signin_error=expired", "a state this browser did not start")

    def test_a_redirect_sign_in_goes_back_where_it_was_asked_and_only_here(self):
        Auth.traded = []
        _a, query, cookies = self.start_web(f"/signin/start?next=%2Fpages%2F{T.PAGE}")
        status, where, _c = self.raw_get(f"/signin/callback?code=code-{'1' * 20}&state={query['state']}", cookie=cookies[0].split(";")[0])
        self.assertEqual((status, where), (303, f"/?signed_in=1&next=%2Fpages%2F{T.PAGE}"))
        for elsewhere in ("//evil.example/x", "https://evil.example/", "/\\evil.example"):
            _a, query, cookies = self.start_web("/signin/start?next=" + urllib.parse.quote(elsewhere, safe=""))
            Auth.traded = []
            where = self.raw_get(f"/signin/callback?code=code-{'1' * 20}&state={query['state']}", cookie=cookies[0].split(";")[0])[1]
            self.assertEqual(where, "/?signed_in=1", elsewhere)

    def test_without_its_own_client_the_view_offers_the_code_alone(self):
        self.config.web_client = ""
        self.addCleanup(setattr, self.config, "web_client", WEB_CLIENT)
        self.assertEqual(self.request("GET", "/api/signin/ways")[1], {"web": False, "code": True})
        self.assertEqual(self.raw_get("/signin/start")[:2], (303, "/?signin=code"))

    def test_who_signed_in_is_read_from_the_id_token_for_the_page_alone(self):
        self.assertEqual(deskview.token_name({"id_token": id_token(preferred_username="nick", email="n@example.org")}), "nick")
        self.assertEqual(deskview.token_name({"id_token": id_token(email="n@example.org")}), "n@example.org")
        for bad in ({}, {"id_token": "x"}, {"id_token": "a.%%%.c"}, {"id_token": id_token(name="")}, {"id_token": id_token(name="x" * 200)}, None):
            self.assertEqual(deskview.token_name(bad), "", bad)


for _name in dir(T.ViewTest):
    if _name.startswith("test_") and _name not in GrantTest.__dict__:
        setattr(GrantTest, _name, None)


if __name__ == "__main__":
    unittest.main()
