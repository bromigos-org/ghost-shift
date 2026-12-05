"""One session item shared with one person outside the company:
that person reads that item and no other.

The mechanism is the proof edition (slice 2b, docs/sessions.md): a sealed
edition whose audience names an account that is not a member of the
company. `Store.edition_access` lets that account read the edition and
stream its items; the reader's `editions` route is the only one a
non-member reaches. This file is the store-level proof that a second item
of the same session, stored next to the shared one, stays refused.

Needs a Postgres (SESSIONS_TEST_DSN), like the other database tests.

The refusals are the store's own: each refused request is checked not to
have reached the object store at all, so the test does not lean on the
stand-in bucket (which, unlike the real one, does not check signatures)."""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_slice2b  # noqa: E402
from test_requests import tenant_of  # noqa: E402
from test_sessions import MEMBER, STRANGER  # noqa: E402
from test_slice2b import EVERYTHING, FakeS3, Slice2bCase  # noqa: E402

READER = ("openid", "lab:read")


class SharedItemTest(Slice2bCase):
    # The edition tests' own helpers (a module attribute, so the runner does not collect EditionTest twice).
    artifact = test_slice2b.EditionTest.artifact
    cut = test_slice2b.EditionTest.cut

    def share(self, session, art, audience):
        status, made = self.cut(session, [{"artifact_id": art}], audience)
        self.assertEqual(status, 200, made)
        eid = made["edition_id"]
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/editions/{eid}/preview?as={(audience.get('subs') or ['owner'])[0]}")[0], 200)
        status, sealed = self.call("POST", f"/v1/t/bromigos/editions/{eid}/seal")
        self.assertEqual((status, sealed["state"]), (200, "sealed"), sealed)
        return eid

    def refused(self, method, path, scopes=READER, data=None):
        """404 for the outsider, and the bucket never asked."""
        before = len(FakeS3.seen)
        status, body = self.call(method, path, data, sub=STRANGER, scopes=scopes)
        self.assertEqual(status, 404, (method, path, body))
        self.assertEqual(len(FakeS3.seen), before, f"{method} {path} reached the object store")

    def test_one_item_shared_with_an_outsider_and_the_other_refused(self):
        anchor, session = self.fleet_session(9851)
        shared = self.artifact(anchor, 51, name="clip.mp4", data=b"shared-clip" * 10)
        other = self.artifact(anchor, 52, name="other.mp4", data=b"not-for-you" * 10)
        self.assertIsNone(self.store.member_role(tenant_of(self.config), STRANGER), "the outsider is not a member of the company")

        # Before it is sealed, a share is its maker's alone, even for the one it names.
        draft = self.cut(session, [{"artifact_id": shared}], {"subs": [STRANGER]})[1]["edition_id"]
        self.refused("GET", f"/v1/t/bromigos/editions/{draft}")
        self.refused("GET", f"/v1/t/bromigos/editions/{draft}/items/1")

        mine = self.share(session, shared, {"subs": [STRANGER]})
        theirs = self.share(session, other, {"subs": [MEMBER]})

        # The shared item: its metadata, and its bytes.
        status, seen = self.call("GET", f"/v1/t/bromigos/editions/{mine}", sub=STRANGER, scopes=READER)
        self.assertEqual(status, 200, seen)
        self.assertEqual(([i["artifact_id"] for i in seen["items"]], [i["name"] for i in seen["items"]], seen["manage"]), ([shared], ["clip.mp4"], False))
        self.assertNotIn("audience", seen, "who else it was shared with is not the outsider's to see")
        status, download = self.call("GET", f"/v1/t/bromigos/editions/{mine}/items/1", sub=STRANGER, scopes=READER)
        self.assertEqual(status, 200)
        self.assertEqual(b"".join(download.chunks), b"shared-clip" * 10)
        download.close()

        # The other item of the same session: refused, by every route to it.
        self.refused("GET", f"/v1/t/bromigos/editions/{theirs}")
        self.refused("GET", f"/v1/t/bromigos/editions/{theirs}/items/1")
        self.refused("GET", f"/v1/t/bromigos/editions/{mine}/items/2")
        self.refused("GET", f"/v1/t/bromigos/sessions/{session}/editions")
        self.refused("GET", f"/v1/t/bromigos/sessions/{session}")
        self.refused("GET", f"/v1/t/bromigos/sessions/{session}/events")
        self.refused("GET", f"/v1/t/bromigos/editions/{mine}/preview?as={STRANGER}")
        # Nor can the outsider share the other item with themself.
        self.refused("POST", f"/v1/t/bromigos/sessions/{session}/editions", EVERYTHING,
                     {"schema": 1, "key": os.urandom(16).hex(), "items": [{"artifact_id": other}], "audience": {"subs": [STRANGER]}})

        # The other item is readable by the one it was shared with: the refusal is the outsider's, not the item's.
        status, seen = self.call("GET", f"/v1/t/bromigos/editions/{theirs}", sub=MEMBER, scopes=READER)
        self.assertEqual((status, [i["artifact_id"] for i in seen["items"]]), (200, [other]))

        # Withdrawn: the outsider reads that it was, and no longer the item.
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/editions/{mine}/revoke")[1]["state"], "revoked")
        status, gone = self.call("GET", f"/v1/t/bromigos/editions/{mine}/items/1", sub=STRANGER, scopes=READER)
        self.assertEqual((status, gone["error"]["code"]), (410, "withdrawn"))
        self.assertIsNone(self.store.member_role(tenant_of(self.config), STRANGER), "still not a member")


if __name__ == "__main__":
    import unittest

    unittest.main()
