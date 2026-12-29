"""Separate links for watching and control (docs/desk.md, "Links to watch
and to control"): each control screen needs a ticket of its own sign-in's,
once, within a minute; an owner's sign-in is asked of the store again for
it; a wheel grant's sign-in has the wheel for minutes, then watches; the
page asks for the ticket and, refused, watches on without reloading."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import deskview  # noqa: E402
import test_deskview as base  # noqa: E402 - the stand-in store and screens


class LinksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = base.serve(base.Store)
        cls.desk = base.serve(base.Desk)
        cls.view_vnc = base.vnc_stand_in(b"RFB 003.008\n")
        cls.control_vnc = base.vnc_stand_in(b"RFB 003.008\nCONTROL")
        cls.config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{cls.store.server_address[1]}", "origin": "https://desk.example",
            "desk": {"host": "127.0.0.1", "status_port": cls.desk.server_address[1], "view_port": cls.view_vnc.getsockname()[1],
                     "control_port": cls.control_vnc.getsockname()[1]},
            "state_dir": tempfile.mkdtemp(), "secure_cookie": False})
        cls.server = deskview.serve(cls.config, host="127.0.0.1", port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]
        cls.view = cls.server.RequestHandlerClass.view

    @classmethod
    def tearDownClass(cls):
        for one in (cls.server, cls.store, cls.desk):
            one.shutdown()
            one.server_close()
        cls.view_vnc.close()
        cls.control_vnc.close()

    request = base.ViewTest.request
    sign_in = base.ViewTest.sign_in
    websocket = base.ViewTest.websocket

    def ticket(self, cookie):
        status, data, _ = self.request("POST", "/api/wheel/ticket", {}, cookie=cookie)
        return status, data.get("ticket") if isinstance(data, dict) else None

    def opens(self, cookie, ticket):
        sock, head, _k = self.websocket(cookie, f"control&ticket={ticket}")
        sock.close()
        return head.split("\r\n")[0].split(" ")[1]

    def test_a_ticket_is_this_sign_ins_once_within_a_minute(self):
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        _s, _d, other = self.sign_in(base.OWNER_TOKEN)
        status, ticket = self.ticket(owner)
        self.assertEqual(status, 200)
        self.assertEqual(self.opens(other, ticket), "403", "another sign-in's ticket, even the same person's")
        status, ticket = self.ticket(owner)
        self.assertEqual(self.opens(owner, ticket), "101")
        self.assertEqual(self.opens(owner, ticket), "403", "once")
        status, ticket = self.ticket(owner)
        key = next(iter(self.view.tickets))
        self.view.tickets[key] = (self.view.tickets[key][0], time.time() - 1)
        self.assertEqual(self.opens(owner, ticket), "403", "within its minute")
        self.assertEqual(self.opens(owner, "x" * 32), "403")
        self.assertEqual(self.request("POST", "/api/wheel/ticket", {}, cookie=owner, origin="https://evil.example")[0], 403)

    def test_an_owners_sign_in_is_asked_of_the_store_again(self):
        # Kept as an owner's, but the store now says this person is a member: no wheel.
        sid = self.view.signins.add(base.MEMBER_TOKEN, "sub-member", "owner")
        status, ticket = self.ticket(f"deskview={sid}")
        self.assertEqual((status, ticket), (403, None))
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        self.assertEqual(self.ticket(member)[0], 403)

    def test_a_wheel_grant_has_the_wheel_for_minutes_then_watches(self):
        sid = self.view.signins.add(None, "sub-owner", "owner", kind="wheel", seconds=3600, wheel_seconds=60)
        status, ticket = self.ticket(f"deskview={sid}")
        self.assertEqual(self.opens(f"deskview={sid}", ticket), "101")
        entry = self.view.signins.entries[deskview.SignIns.key(sid)]
        entry["wheel_until"] = time.time() - 1
        self.assertEqual(self.request("GET", "/api/me", cookie=f"deskview={sid}")[1]["kind"], "view", "watching on")
        status, data, _ = self.request("POST", "/api/wheel/ticket", {}, cookie=f"deskview={sid}")
        self.assertEqual(status, 403)
        self.assertIn("expired", data["error"])
        sock, head, _k = self.websocket(f"deskview={sid}", "view")
        self.assertIn("101", head.split("\r\n")[0], "the screen to watch stays")
        sock.close()

    def test_an_expired_wheel_may_still_hand_back_but_never_take(self):
        """VECTOR is never left paused for a wheel nobody can hold any more."""
        sid = self.view.signins.add(None, "sub-owner", "owner", kind="wheel", seconds=3600, wheel_seconds=60)
        self.view.signins.entries[deskview.SignIns.key(sid)]["wheel_until"] = time.time() - 1
        self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=f"deskview={sid}")[0], 403)
        self.assertNotEqual(self.request("POST", "/api/wheel/done", {"outcome": "failed"}, cookie=f"deskview={sid}")[0], 403)
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        self.assertEqual(self.request("POST", "/api/wheel/done", {"outcome": "failed"}, cookie=member)[0], 403, "an owner's alone")

    def test_a_view_grants_sign_in_lasts_as_long_as_its_link(self):
        sid = self.view.signins.add(None, "sub-member", "member", kind="view", seconds=12 * 3600)
        until = self.view.signins.entries[deskview.SignIns.key(sid)]["until"]
        self.assertAlmostEqual(until - time.time(), 12 * 3600, delta=5)
        self.assertNotIn("wheel_until", self.view.signins.entries[deskview.SignIns.key(sid)])


@unittest.skipUnless(shutil.which("node"), "the page runs in Node here")
class PageTest(unittest.TestCase):
    def run_page(self, answer: str) -> dict:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "novnc", "core"))
        shutil.copy(os.path.join(HERE, "..", "static", "view.js"), os.path.join(root, "view.js"))
        shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
        with open(os.path.join(root, "package.json"), "w") as handle:
            json.dump({"type": "module"}, handle)
        done = subprocess.run(["node", os.path.join(HERE, "js", "links.mjs"), "file://" + os.path.join(root, "view.js"), answer],
                              capture_output=True, text=True, timeout=60, cwd=root)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_the_wheel_opens_with_a_fresh_ticket(self):
        seen = self.run_page("ticket")
        self.assertEqual(seen["open"], ["control&ticket=T-1"], seen)
        self.assertEqual(seen["tickets"], 1)

    def test_refused_the_page_watches_on_and_says_so(self):
        seen = self.run_page("refused")
        self.assertEqual(seen["open"], ["view"], seen)
        self.assertIn("your wheel has expired", seen["notes"])


if __name__ == "__main__":
    unittest.main()
