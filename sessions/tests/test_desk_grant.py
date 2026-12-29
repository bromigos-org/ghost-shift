"""VECTOR's desk in the app (docs/sessions.md, "VECTOR's desk in the app";
sessions.py `desk_grant`): the store signs a 5-minute grant for the desk
viewer, under its own context, so a grant is never a resolution and a
resolution never a grant; a member's is view only, the wheel is a separate
grant and an owner's; and the desk viewer (deskview.check_grant, with
`cryptography`) takes what the store signs.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "deskview"))
import deskview  # noqa: E402
import sessions as S  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, REQUIRE_DB, STRANGER, VIEWER, DatabaseCase  # noqa: E402


@unittest.skipUnless(DSN or REQUIRE_DB, "needs Postgres: SESSIONS_TEST_DSN")
class DeskGrant(DatabaseCase):
    def ask(self, sub, kind, extra=None):
        body = {"kind": kind, **(extra or {})}
        return self.reader.handle("POST", "/v1/t/bromigos/desk/grant", {"authorization": f"Bearer {KEYS.token(sub=sub)}"}, "192.0.2.9",
                                  json.dumps(body).encode())[:2]

    def keys(self):
        return self.reader.handle("GET", "/v1/keys", {}, "192.0.2.9")[1]["resolution"]

    def test_a_member_gets_a_view_grant_the_viewer_takes(self):
        status, minted = self.ask(MEMBER, "view")
        self.assertEqual(status, 200, minted)
        body = deskview.check_grant(minted["grant"], minted["sig"], self.keys(), "bromigos", time.time())
        self.assertIsNotNone(body)
        self.assertEqual((body["kind"], body["role"], body["sub"], body["aud"], body["exp"] - body["iat"]),
                         ("view", "member", MEMBER, "desk-viewer", S.DESK_VIEW_GRANT_SECONDS), "a link to watch lives long")
        self.assertIsNone(deskview.check_grant(minted["grant"], minted["sig"], self.keys(), "northwind", time.time()), "this company only")
        self.assertIsNone(deskview.check_grant(minted["grant"], minted["sig"], self.keys(), "bromigos", time.time() + S.DESK_VIEW_GRANT_SECONDS + 1))
        status, wheel = self.ask(OWNER, "wheel")
        body = deskview.check_grant(wheel["grant"], wheel["sig"], self.keys(), "bromigos", time.time())
        self.assertEqual((status, body["exp"] - body["iat"]), (200, 300), "a wheel link expires in minutes")
        self.assertIsNone(deskview.check_grant(wheel["grant"], wheel["sig"], self.keys(), "bromigos", time.time() + 301), "five minutes")

    def test_the_answer_names_the_companys_view_when_it_has_one(self):
        """The app opens the company's own live view (`desk_view`), so it needs no address of its own."""
        status, minted = self.ask(MEMBER, "view")
        self.assertEqual(status, 200)
        self.assertNotIn("view", minted, "a company without a desk view names none")
        tenants = self.reader.config.tenants
        before = tenants["bromigos"]
        tenants["bromigos"] = dataclasses.replace(before, desk_view="https://desk.example.test")
        try:
            status, minted = self.ask(MEMBER, "view")
        finally:
            tenants["bromigos"] = before
        self.assertEqual((status, minted.get("view")), (200, "https://desk.example.test"))

    def test_the_wheel_is_an_owners_grant_of_its_own(self):
        self.assertEqual(self.ask(MEMBER, "wheel")[0], 403)
        status, minted = self.ask(OWNER, "wheel")
        self.assertEqual(status, 200)
        self.assertEqual(deskview.check_grant(minted["grant"], minted["sig"], self.keys(), "bromigos", time.time())["kind"], "wheel")
        for sub, kind, extra, want in ((STRANGER, "view", None, 404), (VIEWER, "view", None, 404), (OWNER, "admin", None, 400),
                                       (OWNER, "view", {"ttl": 3600}, 400)):
            self.assertEqual(self.ask(sub, kind, extra)[0], want, (sub, kind, extra))

    def test_a_grant_and_a_resolution_are_never_interchangeable(self):
        status, minted = self.ask(OWNER, "view")
        self.assertEqual(status, 200)
        raw = base64.urlsafe_b64decode(minted["grant"] + "=" * (-len(minted["grant"]) % 4))
        body = json.loads(raw)
        # The grant's signature does not check as a resolution's,
        self.assertFalse(S.verify_resolution(body, minted["sig"], self.keys()))
        self.assertTrue(S.verify_resolution(body, minted["sig"], self.keys(), domain=S.DESK_GRANT_DOMAIN))
        # and a resolution's signature over the same bytes does not check as a grant.
        as_resolution = self.store.signer.sign(body)
        self.assertIsNone(deskview.check_grant(minted["grant"], as_resolution, self.keys(), "bromigos", time.time()))
        self.assertNotEqual(S.DESK_GRANT_DOMAIN, S.RESOLUTION_DOMAIN)
        self.assertTrue(S.DESK_GRANT_DOMAIN == deskview.GRANT_DOMAIN, "the viewer checks under the store's context")


if __name__ == "__main__":
    unittest.main()


class DeskViewConfig(unittest.TestCase):
    """`tenants.<slug>.desk_view`: https://host[:port] and nothing after it, or absent."""

    def config(self, view):
        entry = {"members": []} if view is None else {"members": [], "desk_view": view}
        return json.dumps({"tenants": {"bromigos": entry}, "writers": {}})

    def test_its_shape(self):
        self.assertEqual(S.parse_config(self.config(None)).tenants["bromigos"].desk_view, "")
        self.assertEqual(S.parse_config(self.config("https://desk.example.test")).tenants["bromigos"].desk_view, "https://desk.example.test")
        for bad in ("http://desk.example.test", "https://desk.example.test/", "https://desk.example.test/x", "desk.example.test", 3,
                    "https://DESK.example", "https://a b"):
            with self.assertRaises(S.ConfigError, msg=bad):
                S.parse_config(self.config(bad))
