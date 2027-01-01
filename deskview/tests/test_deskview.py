"""The live view of VECTOR's desk, against a stand-in session store and a
stand-in desk (docs/desk.md, "The live view")."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import deskview  # noqa: E402

OWNER_TOKEN = "owner-token-" + "a" * 30
MEMBER_TOKEN = "member-token-" + "b" * 30
STRANGER_TOKEN = "stranger-token-" + "c" * 30
SESSION = "ses_0123456789abcdefghjkmnpqrs"


class Store(http.server.BaseHTTPRequestHandler):
    """The store's people's port, as far as the view uses it."""
    sent: list = []
    saved: list = []
    allowed: list = []
    kept: list = []
    commented: list = []
    life: list = []
    shared: list = []

    def log_message(self, *_a):
        pass

    def _who(self):
        token = (self.headers.get("Authorization") or "")[len("Bearer "):]
        return {OWNER_TOKEN: ("sub-owner", "owner"), MEMBER_TOKEN: ("sub-member", "member"), STRANGER_TOKEN: ("sub-x", None)}.get(token)

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        who = self._who()
        if who is None:
            return self._send(401, {"error": {"code": "unauthorized"}})
        if self.path == "/v1/me":
            tenants = [{"slug": "bromigos", "role": who[1]}] if who[1] else [{"slug": "other", "role": "owner"}]
            return self._send(200, {"schema": 1, "sub": who[0], "tenants": tenants})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/live":
            # An owners' page: the store answers a member 404, as for a page that is not there.
            if who[1] != "owner":
                return self._send(404, {"error": {"code": "not_found"}})
            return self._send(200, {"schema": 1, "page": {"page_id": PAGE, "title": "Signups", "version": 2, "state": "final"},
                                    "widgets": [{"id": "n", "kind": "number", "reading": {"state": "ok", "data": {"value": 3}}}], "refresh_s": 60})
        if self.path.startswith(f"/v1/t/bromigos/pages/{PAGE}/widgets/how/diagram?"):
            # A diagram as the store drew it: owners only on this page, like its live read.
            if who[1] != "owner":
                return self._send(404, {"error": {"code": "not_found"}})
            look = self.path.split("look=")[1].split("&")[0]
            return self._send(200, {"schema": 1, "state": "ok", "look": look, "svg": "<svg xmlns='http://www.w3.org/2000/svg'/>", "width": 10, "height": 10,
                                    "nodes": [], "source": "a -> b"})
        if self.path in ("/v1/t/bromigos/page-shares", f"/v1/t/bromigos/pages/{PAGE}/shares"):
            return self._send(200, {"schema": 1, "shares": [{"share_id": "shr_" + "a" * 26, "with": "outside", "label": "Investor", "state": "live"}]})
        if self.path == "/v1/t/bromigos/page-shares/policy":
            return self._send(200, {"schema": 1, "enabled": True, "lapse_days": 30})
        if self.path == "/v1/t/bromigos/pages/shared-with-me":
            return self._send(200, {"schema": 1, "pages": [{"page_id": PAGE, "title": "Signups", "with": "company"}]})
        if self.path == "/v1/t/bromigos/pages/deleted":
            return self._send(200, {"schema": 1, "pages": [{"page_id": PAGE, "title": "Signups", "deleted": True, "restore_until": "2026-12-30T00:00:00Z"}]})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/comments":
            return self._send(200, {"schema": 1, "page_id": PAGE, "comments": [{"number": 1, "body": "Is this 7 days?", "anchor": "here", "replies": []}]})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/shown":
            return self._send(200, {"schema": 1, "page_id": PAGE, "shown": [{"number": 1, "version": 2, "occasion": "call", "call": "2026-11-28"}]})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/shown/2":
            return self._send(200, {"schema": 1, "page": {"page_id": PAGE, "title": "Signups", "version": 2}, "layout": "grid",
                                    "shown": {"number": 2, "version": 2, "occasion": "kept", "label": "Exported"},
                                    "widgets": [], "capped": [], "cap": {"widget_bytes": 65536, "total_bytes": 524288}})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/shown/1":
            return self._send(200, {"schema": 1, "page": {"page_id": PAGE, "title": "Signups", "version": 2}, "shown": {"number": 1, "occasion": "call"},
                                    "widgets": [], "capped": [], "cap": {"widget_bytes": 65536, "total_bytes": 524288}})
        if self.path == "/v1/t/bromigos/page-groups":
            return self._send(200, {"schema": 1, "groups": [{"group_id": GROUP, "title": "Launch", "kind": "set", "pages": 1, "pinned": True}]})
        if self.path == f"/v1/t/bromigos/page-groups/{GROUP}":
            return self._send(200, {"schema": 1, "group": {"group_id": GROUP, "title": "Launch"}, "pages": [{"page_id": PAGE, "title": "Signups"}]})
        if self.path == "/v1/t/bromigos/pages":
            return self._send(200, {"schema": 1, "pages": [{"page_id": PAGE, "title": "Signups"}]})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}":
            return self._send(200, {"schema": 1, "page": {"page_id": PAGE, "version": 2}, "version": 2,
                                    "declaration": {"title": "Signups", "widgets": [{"id": "n", "kind": "note", "title": "Why", "options": {"text": "x"}}]}})
        if self.path.startswith("/v1/t/bromigos/resolve?ref=bromigos-org%2Fagents%2312"):
            return self._send(200, {"session_id": SESSION})
        if self.path.startswith(f"/v1/t/bromigos/sessions/{SESSION}/messages"):
            return self._send(200, {"messages": [{"number": 1, "text": "Show the signups", "to_session": SESSION, "state": "queued",
                                                  "from": {"kind": "person", "sub": "sub-owner"}, "created_at": "2026-11-30T20:00:00Z"},
                                                 {"number": 2, "text": "a ghost's note", "to_session": SESSION, "from": {"kind": "ghost"}}]})
        return self._send(404, {"error": {"code": "not_found"}})

    def do_POST(self):
        who = self._who()
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if who is None:
            return self._send(401, {"error": {"code": "unauthorized"}})
        if self.path == "/v1/t/bromigos/pages":
            Store.saved.append((who[0], body))
            if body.get("base") != 2:
                return self._send(409, {"error": {"code": "stale_version", "message": "x"}, "current_version": 2})
            said = {"screened": {"said": "A name was taken out: customers' names are not kept here.", "taken": [{"what": "name", "word": "Sarah"}]}} \
                if "Sarah" in json.dumps(body) else {}
            return self._send(200, {"schema": 1, "status": "saved", "page_id": body["page"], "version": 3, **said})
        if self.path in (f"/v1/t/bromigos/pages/{PAGE}/share", "/v1/t/bromigos/page-shares/shr_" + "a" * 26 + "/invite",
                         "/v1/t/bromigos/page-shares/shr_" + "a" * 26 + "/revoke", "/v1/t/bromigos/page-shares/policy"):
            Store.shared.append((who[0], self.path.rsplit("/", 1)[1], body))
            return self._send(200, {"schema": 1, "status": "ok"})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/widgets/plan/lease":
            if who[1] == "owner":
                return self._send(409, {"error": {"code": "held", "message": "a member is editing this note"}, "holder": {"kind": "person", "name": "a member"},
                                        "until": "2026-12-01T20:01:30Z"})
            return self._send(200, {"schema": 1, "status": "released" if body.get("release") else "held", "until": "2026-12-01T20:01:30Z", "seconds": 90})
        if self.path in (f"/v1/t/bromigos/pages/{PAGE}/delete", f"/v1/t/bromigos/pages/{PAGE}/restore", f"/v1/t/bromigos/pages/{PAGE}/review",
                         f"/v1/t/bromigos/pages/{PAGE}/rights"):
            Store.life.append((who[0], self.path.rsplit("/", 1)[1], body))
            return self._send(200, {"schema": 1, "status": self.path.rsplit("/", 1)[1], "page_id": PAGE})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/comments":
            Store.commented.append((who[0], body))
            return self._send(200, {"schema": 1, "status": "made", "number": 2})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/comments/1/state":
            return self._send(200, {"schema": 1, "status": "resolved", "state": "resolved"})
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/shown":
            Store.kept.append((who[0], body))
            return self._send(200, {"schema": 1, "status": "kept", "page_id": PAGE, "number": 2, "version": 2, "capped": []})
        if self.path == "/v1/t/bromigos/pages/names":
            Store.allowed.append((who[0], body))
            return self._send(200, {"schema": 1, "names": [{"name": body["name"], "by": {"kind": "person", "id": who[0]}, "at": "2026-11-30T00:00:00Z"}]})
        if self.path == f"/v1/t/bromigos/sessions/{SESSION}/messages":
            Store.sent.append((who[0], body))
            return self._send(200, {"status": "sent", "message_id": "msg_x", "number": 3, "state": "queued"})
        return self._send(404, {"error": {"code": "not_found"}})


class Bucket(http.server.BaseHTTPRequestHandler):
    """The agent-media bucket as the view reads it: a signed GET of one key."""
    seen: list = []

    def log_message(self, *_a):
        pass

    def do_GET(self):
        Bucket.seen.append((self.path, self.headers.get("Authorization") or ""))
        files = {"/agent-media/bromigos/900-1/pricing.html": b"<h1>Pricing</h1><script>1</script>"}
        raw = files.get(self.path)
        if raw is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Desk(http.server.BaseHTTPRequestHandler):
    mode = "call"
    seat_asks: list = []
    seat_answer = 200

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/seat/open" or Desk.seat_answer == 404:
            self.send_error(404)
            return
        Desk.seat_asks.append(body)
        raw = json.dumps({"ok": True} if Desk.seat_answer == 200 else {"ok": False, "error": "opened a moment ago"}).encode()
        self.send_response(Desk.seat_answer)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_a):
        pass

    def do_GET(self):
        if self.path == "/status" and Desk.mode == "sign_in":
            body = {"schema": 1, "desk": "VECTOR", "state": "signing in", "date": "2026-12-04", "repo": "example-org/control", "issue": 0,
                    "business": "Bromigos", "mode": "sign_in", "seat": "signing_in"}
        elif self.path == "/status":
            body = {"schema": 1, "desk": "VECTOR", "state": "listening", "date": "2026-12-04", "repo": "example-org/control", "issue": 12, "business": "Bromigos"}
        elif self.path.startswith("/replies"):
            body = {"replies": [{"n": 1, "at": "2026-11-30T20:00:05Z", "who": "", "text": "On it."}]}
        else:
            self.send_error(404)
            return
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def vnc_stand_in(greeting: bytes):
    """A TCP server that greets like an RFB server and echoes what it gets."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)

    def run():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return

            def one(c):
                c.sendall(greeting)
                try:
                    while True:
                        data = c.recv(4096)
                        if not data:
                            break
                        c.sendall(data)
                except OSError:
                    pass
                c.close()
            threading.Thread(target=one, args=(conn,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    return listener


PAGE = "pg_" + "b" * 26
GROUP = "pgg_" + "c" * 26


class ViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = serve(Store)
        cls.desk = serve(Desk)
        cls.view_vnc = vnc_stand_in(b"RFB 003.008\n")
        cls.control_vnc = vnc_stand_in(b"RFB 003.008\nCONTROL")
        cls.state = tempfile.mkdtemp()
        cls.bucket = serve(Bucket)
        keys = tempfile.mkdtemp()
        for name, value in (("access", "deskview-bromigos-ro"), ("secret", "s" * 40)):
            with open(os.path.join(keys, name), "w") as handle:
                handle.write(value + "\n")
        cls.config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{cls.store.server_address[1]}", "origin": "https://desk.example",
            "desk": {"host": "127.0.0.1", "status_port": cls.desk.server_address[1], "view_port": cls.view_vnc.getsockname()[1],
                     "control_port": cls.control_vnc.getsockname()[1], "seat": "seat@example.com"},
            "state_dir": cls.state, "secure_cookie": False,
            "media": {"endpoint": f"http://127.0.0.1:{cls.bucket.server_address[1]}", "bucket": "agent-media", "region": "us-east-1", "prefix": "bromigos",
                      "access_key_file": os.path.join(keys, "access"), "secret_key_file": os.path.join(keys, "secret")}})
        cls.server = deskview.serve(cls.config, host="127.0.0.1", port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]

    def request(self, method, path, body=None, cookie="", origin="https://desk.example", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Origin": origin} if origin else {}
        if cookie:
            h["Cookie"] = cookie
        if body is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw
        return response.status, data, response.getheader("Set-Cookie") or ""

    def sign_in(self, token):
        status, data, cookie = self.request("POST", "/api/signin", {"token": token})
        return status, data, cookie.split(";")[0]

    def test_health_and_the_page(self):
        self.assertEqual(self.request("GET", "/healthz")[:2], (200, {"status": "ok"}))
        status, page, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"VECTOR", page)
        self.assertEqual(self.request("GET", "/../deskview.py")[0], 404)
        self.assertEqual(self.request("GET", "/api/me")[0], 401)

    def test_only_the_companys_people_sign_in(self):
        self.assertEqual(self.sign_in(STRANGER_TOKEN)[0], 403)
        self.assertEqual(self.sign_in("short")[0], 400)
        self.assertEqual(self.sign_in("unknown-token-" + "d" * 30)[0], 403)
        status, data, cookie = self.sign_in(MEMBER_TOKEN)
        self.assertEqual((status, data["role"]), (200, "member"))
        self.assertTrue(cookie.startswith("deskview="))
        self.assertEqual(self.request("GET", "/api/me", cookie=cookie)[1]["role"], "member")

    def test_a_sign_in_from_another_site_is_refused(self):
        status, _data, _cookie = self.request("POST", "/api/signin", {"token": OWNER_TOKEN}, origin="https://evil.example")
        self.assertEqual(status, 403)

    def test_the_sign_in_lasts_and_the_file_holds_no_cookie(self):
        _s, _d, cookie = self.sign_in(OWNER_TOKEN)
        raw = open(os.path.join(self.state, "signins.json")).read()
        self.assertNotIn(cookie.split("=", 1)[1], raw)
        self.assertEqual(oct(os.stat(os.path.join(self.state, "signins.json")).st_mode & 0o777), "0o600")
        again = deskview.SignIns(self.state)
        self.assertIsNotNone(again.find(cookie.split("=", 1)[1]))
        self.request("POST", "/api/signout", {}, cookie=cookie)
        self.assertEqual(self.request("GET", "/api/me", cookie=cookie)[0], 401)

    def test_a_living_page_for_whom_the_store_says(self):
        path = f"/pages/{PAGE}"
        status, _data, _ = self.request("GET", path)
        self.assertEqual(status, 303, "sign in first")
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        status, shell, _ = self.request("GET", path, cookie=owner)
        self.assertEqual(status, 200)
        self.assertIn(b"pages.js", shell)
        status, live, _ = self.request("GET", f"/api/pages/{PAGE}/live", cookie=owner)
        self.assertEqual((status, live["page"]["version"], live["widgets"][0]["reading"]["data"]["value"]), (200, 2, 3))
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/live", cookie=member)[0], 404, "the store decides who opens it")
        self.assertEqual(self.request("GET", "/api/pages/not-a-page/live", cookie=owner)[0], 404)
        self.assertEqual(self.request("GET", "/pages/../deskview.py", cookie=owner)[0], 404)

    def test_a_diagram_is_drawn_by_the_store_for_whom_it_says(self):
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        status, drawn, _ = self.request("GET", f"/api/pages/{PAGE}/widgets/how/diagram?look=plain&theme=dark", cookie=owner)
        self.assertEqual((status, drawn["look"], drawn["source"]), (200, "plain", "a -> b"))
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/widgets/how/diagram?look=neon", cookie=owner)[0], 400)
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/widgets/how/diagram", cookie=member)[0], 404, "the store decides who opens it")
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/widgets/how/diagram")[0], 401)

    def test_the_shelf_and_a_group(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("GET", "/pages")[0], 303)
        self.assertEqual(self.request("GET", "/pages", cookie=member)[0], 200)
        self.assertEqual(self.request("GET", f"/groups/{GROUP}", cookie=member)[0], 200)
        self.assertEqual(self.request("GET", "/api/groups", cookie=member)[1]["groups"][0]["title"], "Launch")
        self.assertEqual(self.request("GET", f"/api/groups/{GROUP}", cookie=member)[1]["pages"][0]["page_id"], PAGE)
        self.assertEqual(self.request("GET", "/api/pages", cookie=member)[1]["pages"][0]["title"], "Signups")

    def test_a_person_edits_a_page_as_its_next_version(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        status, page, _ = self.request("GET", f"/api/pages/{PAGE}", cookie=member)
        self.assertEqual((status, page["version"]), (200, 2))
        edit = {"title": "Signups", "widgets": page["declaration"]["widgets"], "base": 2, "why": "Fixed the note"}
        status, saved, _ = self.request("POST", f"/api/pages/{PAGE}/save", edit, cookie=member)
        self.assertEqual((status, saved["version"]), (200, 3))
        sub, body = Store.saved[-1]
        self.assertEqual((sub, body["page"], body["why"]), ("sub-member", PAGE, "Fixed the note"), "under the person's own account")
        self.assertRegex(body["key"], r"^[0-9a-f]{32}$")
        status, said, _ = self.request("POST", f"/api/pages/{PAGE}/save", {**edit, "base": 1}, cookie=member)
        self.assertEqual((status, said["current_version"]), (409, 2))
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/save", {**edit, "audience": "owners"}, cookie=member)[0], 400)
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/save", edit, cookie=member, origin="https://evil.example")[0], 403)
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/save", edit)[0], 401)

    def test_comments_on_a_page_under_the_persons_own_account(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/comments", cookie=member)[1]["comments"][0]["body"], "Is this 7 days?")
        status, made, _ = self.request("POST", f"/api/pages/{PAGE}/comments", {"body": "Make it 30", "widget": "n", "to_vector": True}, cookie=member)
        self.assertEqual((status, made["number"]), (200, 2))
        sub, body = Store.commented[-1]
        self.assertEqual((sub, body["body"], body["to_vector"]), ("sub-member", "Make it 30", True))
        self.assertRegex(body["key"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/comments", {"body": "x", "by": "vector"}, cookie=member)[0], 400)
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/comments/1/state", {"state": "resolved"}, cookie=member)[1]["state"], "resolved")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/comments/1/state", {"state": "gone"}, cookie=member)[0], 400)
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/comments", {"body": "x"}, cookie=member, origin="https://evil.example")[0], 403)

    def test_sharing_under_the_persons_own_account(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("GET", "/api/page-shares", cookie=member)[1]["shares"][0]["label"], "Investor")
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/shares", cookie=member)[0], 200)
        self.assertEqual(self.request("GET", "/api/pages/shared-with-me", cookie=member)[1]["pages"][0]["with"], "company")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/share", {"with": "company"}, cookie=member)[0], 200)
        self.assertEqual(Store.shared[-1], ("sub-member", "share", {"schema": 1, "with": "company"}))
        share = "shr_" + "a" * 26
        self.assertEqual(self.request("POST", f"/api/page-shares/{share}/invite", {"sha256": "0" * 64, "invitees": [{"label": "Investor"}]}, cookie=member)[0], 200)
        self.assertEqual(self.request("POST", f"/api/page-shares/{share}/revoke", {}, cookie=member)[0], 200)
        self.assertEqual(self.request("POST", f"/api/page-shares/{share}/invite", {"email": "x@example.org"}, cookie=member)[0], 400, "never an email")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/share", {"with": "company"}, cookie=member, origin="https://evil.example")[0], 403)
    def test_a_note_is_leased_while_one_person_types(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        status, held, _ = self.request("POST", f"/api/pages/{PAGE}/widgets/plan/lease", {}, cookie=member)
        self.assertEqual((status, held["status"], held["seconds"]), (200, "held", 90))
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/widgets/plan/lease", {"release": True}, cookie=member)[1]["status"], "released")
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        status, waiting, _ = self.request("POST", f"/api/pages/{PAGE}/widgets/plan/lease", {}, cookie=owner)
        self.assertEqual((status, waiting["holder"]["name"]), (409, "a member"))
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/widgets/plan/lease", {"release": "yes"}, cookie=member)[0], 400)

    def test_a_page_is_deleted_restored_reviewed_and_exported_as_one_stamped_file(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        for what, body in (("delete", {}), ("restore", {}), ("review", {"by": "2027-01-15", "owner": "Nick"})):
            status, answer, _ = self.request("POST", f"/api/pages/{PAGE}/{what}", body, cookie=member)
            self.assertEqual((status, answer["status"]), (200, what))
        self.assertEqual(Store.life[-1], ("sub-member", "review", {"schema": 1, "by": "2027-01-15", "owner": "Nick"}), "under the person's own account")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/delete", {"owner": "x"}, cookie=member)[0], 400)
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/rights", {"edit": "owners"}, cookie=owner)[0], 200)
        self.assertEqual(Store.life[-1], ("sub-owner", "rights", {"schema": 1, "edit": "owners"}), "under the owner's own account")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/rights", {"edit": "owners", "by": "x"}, cookie=owner)[0], 400)
        self.assertEqual(self.request("GET", "/api/pages/deleted", cookie=member)[1]["pages"][0]["deleted"], True)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", f"/api/pages/{PAGE}/export", headers={"Cookie": member, "Origin": "https://desk.example"})
        response = conn.getresponse()
        text = response.read().decode("utf-8")
        conn.close()
        self.assertEqual(response.status, 200)
        self.assertIn('attachment; filename="signups-v2.html"', response.getheader("Content-Disposition") or "")
        self.assertIn('<meta name="page-export" content="1">', text)
        self.assertIn("this file reads nothing", text)
        self.assertNotIn("api/pages", text.split("<script>")[0], "the page's data is inside the file")
        self.assertEqual(Store.kept[-1][1]["label"], "Exported", "built from a copy as shown, kept now")

    def test_a_page_as_shown_opens_and_a_person_keeps_one(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("GET", f"/pages/{PAGE}/shown/1")[0], 303)
        self.assertEqual(self.request("GET", f"/pages/{PAGE}/shown/1", cookie=member)[0], 200)
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/shown", cookie=member)[1]["shown"][0]["call"], "2026-11-28")
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/shown/1", cookie=member)[1]["shown"]["occasion"], "call")
        status, kept, _ = self.request("POST", f"/api/pages/{PAGE}/keep", {}, cookie=member)
        self.assertEqual((status, kept["number"]), (200, 2))
        sub, body = Store.kept[-1]
        self.assertEqual((sub, body["schema"]), ("sub-member", 1), "under the person's own account")
        self.assertRegex(body["key"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.request("POST", f"/api/pages/{PAGE}/keep", {}, cookie=member, origin="https://evil.example")[0], 403)

    def test_what_the_screen_took_out_is_said_and_an_owner_keeps_a_name(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        page = self.request("GET", f"/api/pages/{PAGE}", cookie=member)[1]
        widgets = page["declaration"]["widgets"] + [{"id": "n9", "kind": "note", "title": "Next", "options": {"text": "Call Sarah"}}]
        status, saved, _ = self.request("POST", f"/api/pages/{PAGE}/save", {"title": "Signups", "widgets": widgets, "base": 2}, cookie=member)
        self.assertEqual((status, saved["screened"]["taken"]), (200, [{"what": "name", "word": "Sarah"}]), "said to the person who typed it")
        self.assertEqual(self.request("POST", "/api/pages/names", {"name": "sarah", "allow": True}, cookie=member)[0], 403, "an owner's")
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        status, names, _ = self.request("POST", "/api/pages/names", {"name": "sarah", "allow": True}, cookie=owner)
        self.assertEqual((status, names["names"][0]["name"]), (200, "sarah"))
        self.assertEqual(Store.allowed[-1], ("sub-owner", {"schema": 1, "name": "sarah", "allow": True}), "under the owner's own account")
        self.assertEqual(self.request("POST", "/api/pages/names", {"name": "sarah"}, cookie=owner)[0], 400)

    def test_an_owner_has_the_desk_open_googles_sign_in_for_the_seat(self):
        """The guided sign-in: an owner's ask reaches the desk with the seat's address from the view's
        settings, never from the page; a member's never does."""
        Desk.seat_asks = []
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        self.assertEqual(self.request("GET", "/api/desk", cookie=owner)[1]["seat"], "seat@example.com")
        status, data, _ = self.request("POST", "/api/seat/open", {"email": "someone@evil.example"}, cookie=owner)
        self.assertEqual((status, data), (200, {"ok": True}))
        self.assertEqual(Desk.seat_asks, [{"email": "seat@example.com"}])
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        self.assertEqual(self.request("POST", "/api/seat/open", {}, cookie=member)[0], 403)
        self.assertEqual(self.request("POST", "/api/seat/open", {}, cookie=owner, origin="https://evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/seat/open", {})[0], 401)
        self.assertEqual(len(Desk.seat_asks), 1)
        Desk.seat_answer = 429
        self.addCleanup(setattr, Desk, "seat_answer", 200)
        self.assertEqual(self.request("POST", "/api/seat/open", {}, cookie=owner)[0], 429)
        Desk.seat_answer = 404
        self.assertEqual(self.request("POST", "/api/seat/open", {}, cookie=owner)[0], 501, "a desk from before the guided sign-in")

    def test_a_desk_that_is_not_running_opens_nothing(self):
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        port = self.config.status_port
        self.config.status_port = 1
        self.addCleanup(setattr, self.config, "status_port", port)
        self.assertEqual(self.request("POST", "/api/seat/open", {}, cookie=owner)[0], 503)

    def test_a_seat_is_one_lower_case_address(self):
        for bad in ("Seat@Example.com", "vector", "a@b.c&x=y"):
            with self.assertRaises(SystemExit):
                deskview.Config({"tenant": "bromigos", "store": "http://s", "origin": "https://desk.example", "state_dir": "/tmp",
                                 "desk": {"host": "desk", "seat": bad}})

    def test_a_sign_in_desk_is_read_with_no_call_session(self):
        """`bromigos desk sign-in`: the desk's state and its seat, with no call to resolve in the store."""
        _s, _d, cookie = self.sign_in(MEMBER_TOKEN)
        Desk.mode = "sign_in"
        self.addCleanup(setattr, Desk, "mode", "call")
        status, data, _ = self.request("GET", "/api/desk", cookie=cookie)
        self.assertEqual((status, data["session"], data["desk"]["mode"], data["desk"]["seat"]), (200, None, "sign_in", "signing_in"))

    def test_chat_goes_to_the_calls_session_as_the_person(self):
        _s, _d, cookie = self.sign_in(MEMBER_TOKEN)
        status, data, _ = self.request("GET", "/api/desk", cookie=cookie)
        self.assertEqual((status, data["session"], data["desk"]["issue"]), (200, SESSION, 12))
        Store.sent.clear()
        status, data, _ = self.request("POST", "/api/chat", {"text": "Pull up last week's signups"}, cookie=cookie)
        self.assertEqual(status, 200)
        (sub, body), = Store.sent
        self.assertEqual(sub, "sub-member")
        self.assertEqual((body["kind"], body["text"], body["from_session"]), ("note", "Pull up last week's signups", None))
        self.assertRegex(body["key"], r"^[0-9a-f]{32}$")
        status, feed, _ = self.request("GET", "/api/chat?reply=0&message=0", cookie=cookie)
        self.assertEqual([m["text"] for m in feed["messages"]], ["Show the signups"], "a person's messages only")
        self.assertEqual(feed["replies"][0]["text"], "On it.")
        self.assertEqual(self.request("POST", "/api/chat", {"text": ""}, cookie=cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/chat", {"text": "x"}, cookie=cookie, origin="https://evil.example")[0], 403)

    def websocket(self, cookie, mode, origin="https://desk.example"):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (f"GET /ws?mode={mode} HTTP/1.1\r\nHost: desk.example\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\nOrigin: {origin}\r\nCookie: {cookie}\r\n\r\n")
        sock.sendall(request.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1)
            if not chunk:
                break
            head += chunk
        return sock, head.decode(), key

    def read_server_frame(self, sock):
        first, second = deskview.read_exact(sock, 2)
        size = second & 0x7F
        if size == 126:
            size = int.from_bytes(deskview.read_exact(sock, 2), "big")
        return first & 0x0F, deskview.read_exact(sock, size)

    def masked(self, payload, opcode=0x2):
        mask = os.urandom(4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + data

    def test_the_screen_view_only_for_members_and_the_wheel_for_owners(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        sock, head, key = self.websocket(member, "view")
        self.assertIn("101", head.split("\r\n")[0])
        self.assertIn(f"Sec-WebSocket-Accept: {deskview.accept_key(key)}", head)
        self.assertIn("Sec-WebSocket-Protocol: binary", head)
        self.assertEqual(self.read_server_frame(sock), (0x2, b"RFB 003.008\n"))
        sock.sendall(self.masked(b"RFB 003.008\n"))
        self.assertEqual(self.read_server_frame(sock), (0x2, b"RFB 003.008\n"))
        sock.close()
        _sock, head, _k = self.websocket(member, "control")
        self.assertIn("403", head.split("\r\n")[0])
        _s, _d, owner = self.sign_in(OWNER_TOKEN)
        _sock, head, _k = self.websocket(owner, "control")
        self.assertIn("403", head.split("\r\n")[0], "each control screen needs a ticket of its own")
        ticket = self.request("POST", "/api/wheel/ticket", {}, cookie=owner)[1]["ticket"]
        sock, head, _k = self.websocket(owner, f"control&ticket={ticket}")
        self.assertIn("101", head.split("\r\n")[0])
        self.assertEqual(self.read_server_frame(sock)[1], b"RFB 003.008\nCONTROL")
        sock.close()
        _sock, head, _k = self.websocket(owner, "view", origin="https://evil.example")
        self.assertIn("403", head.split("\r\n")[0])
        _sock, head, _k = self.websocket("deskview=" + "x" * 43, "view")
        self.assertIn("401", head.split("\r\n")[0])

    def test_an_unmasked_client_frame_ends_it(self):
        _s, _d, member = self.sign_in(MEMBER_TOKEN)
        sock, _head, _k = self.websocket(member, "view")
        self.read_server_frame(sock)
        sock.sendall(bytes([0x82, 3]) + b"abc")
        sock.settimeout(5)
        rest = b""
        try:
            while True:
                chunk = sock.recv(100)
                if not chunk:
                    break
                rest += chunk
        except OSError:
            pass
        self.assertNotIn(b"abc", rest)

    def test_what_a_call_made_opens_afterwards_for_members_only(self):
        status, _body, _c = self.request("GET", "/made/bromigos/900-1/pricing.html", origin="")
        self.assertEqual(status, 303, "signed out: to the sign-in first")
        _s, _d, cookie = self.sign_in(MEMBER_TOKEN)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/made/bromigos/900-1/pricing.html", headers={"Cookie": cookie})
        response = conn.getresponse()
        body = response.read()
        self.assertEqual((response.status, body), (200, b"<h1>Pricing</h1><script>1</script>"))
        self.assertIn("sandbox allow-scripts", response.getheader("Content-Security-Policy"))
        self.assertNotIn("allow-same-origin", response.getheader("Content-Security-Policy"))
        path, auth = Bucket.seen[-1]
        self.assertEqual(path, "/agent-media/bromigos/900-1/pricing.html")
        self.assertTrue(auth.startswith("AWS4-HMAC-SHA256 Credential=deskview-bromigos-ro/"))
        self.assertNotIn("s" * 40, auth)
        for key in ("northwind/900-1/pricing.html", "bromigos/900-1/../x.html", "bromigos/900-1/run.exe", "bromigos/900-1/gone.html"):
            status, _b, _c2 = self.request("GET", "/made/" + key, cookie=cookie, origin="")
            self.assertEqual(status, 404, key)

    def test_a_slow_browser_keeps_the_screen_through_view_control_view(self):
        # The owner on desk-northwind, 2026-12-09: with the 5 s send wait (#2115) the wheel closed after ~2 s
        # and then every screen did. A browser that is slow but still taking the screen (a 1600x900 first
        # frame, ~5.7 MB, over a throttled socket, with a pause) keeps each screen: view, wheel, view.
        first = 1600 * 900 * 4
        for mode in ("view", "control", "view"):
            browser, client = socket.socketpair()
            desk, upstream = socket.socketpair()
            for sock in (browser, client):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            done = threading.Event()
            threading.Thread(target=lambda: (deskview.bridge(client, upstream, threading.Lock()), done.set()), daemon=True).start()
            threading.Thread(target=lambda: desk.sendall(bytes(range(256)) * (first // 256)), daemon=True).start()
            browser.settimeout(10)
            got, raw, started, paused = 0, b"", time.time(), False
            while got < first:
                chunk = browser.recv(65536)
                self.assertTrue(chunk, f"{mode}: the bridge closed a slow browser after {got} of {first} bytes")
                raw += chunk
                while len(raw) >= 2:
                    size, head = raw[1] & 0x7F, 2
                    if size == 126:
                        size, head = int.from_bytes(raw[2:4], "big"), 4
                    elif size == 127:
                        size, head = int.from_bytes(raw[2:10], "big"), 10
                    if len(raw) < head + size:
                        break
                    self.assertEqual(raw[0] & 0x0F, 0x2, mode)
                    got += size
                    raw = raw[head + size:]
                if not paused and got > first // 2:
                    paused = True
                    time.sleep(1.5)   # a slow phone: takes nothing for a moment, then goes on
                else:
                    time.sleep(0.002)   # a throttled link
            self.assertEqual(got, first, mode)
            self.assertFalse(done.is_set(), f"{mode}: the screen stays open")
            self.assertLess(time.time() - started, 30)
            browser.sendall(self.masked(b"", 0x8))   # the page switches screens: a close frame
            self.assertTrue(done.wait(5), mode)
            for sock in (browser, client, desk, upstream):
                sock.close()

    def test_on_sigterm_every_desk_socket_is_closed_and_the_view_stops(self):
        # 2026-12-08: the lab replaced the view's pod while the owner was at the wheel, and the
        # desk's x11vnc never answered a new screen again. The view now closes every desk socket
        # when told to stop, so x11vnc reads each one's end at once instead of waiting on a peer
        # that is gone; then it stops serving.
        desk_listen = socket.socket()
        desk_listen.bind(("127.0.0.1", 0))
        desk_listen.listen(4)
        pairs, desks, dones = [], [], []
        for _ in range(2):
            browser, client = socket.socketpair()
            upstream = socket.create_connection(desk_listen.getsockname())
            desk, _addr = desk_listen.accept()
            done = threading.Event()
            threading.Thread(target=lambda c=client, u=upstream, d=done: (deskview.bridge(c, u, threading.Lock()), d.set()),
                             daemon=True).start()
            pairs.append((browser, client, upstream))
            desks.append(desk)
            dones.append(done)
        deadline = time.time() + 5
        mine = {(client, upstream) for _browser, client, upstream in pairs}
        while not mine <= deskview.SCREENS and time.time() < deadline:
            time.sleep(0.02)
        self.assertLessEqual(mine, deskview.SCREENS)
        server = deskview.Server(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
        served = threading.Event()
        threading.Thread(target=lambda: (server.serve_forever(poll_interval=0.05), served.set()), daemon=True).start()
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        deskview.stop_on_term(server)
        os.kill(os.getpid(), signal.SIGTERM)
        for desk in desks:
            desk.settimeout(5)
            self.assertEqual(desk.recv(16), b"", "the desk's x11vnc reads the screen's end (FIN), not silence")
        for done in dones:
            self.assertTrue(done.wait(5))
        self.assertTrue(served.wait(5), "the view stops serving, so the process exits within the pod's grace")
        self.assertFalse(mine & deskview.SCREENS)
        server.server_close()
        for sock in desks + [s for pair in pairs for s in pair] + [desk_listen]:
            sock.close()

    def test_frames(self):
        self.assertEqual(deskview.encode_frame(b"hi"), b"\x82\x02hi")
        self.assertEqual(deskview.encode_frame(b"x" * 300)[:4], b"\x82\x7e\x01\x2c")
        self.assertEqual(deskview.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")


if __name__ == "__main__":
    unittest.main()
