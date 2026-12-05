"""No answer names a person by their account id (docs/sessions.md,
"People"): across the lines, people and pages routes, a person is their
handle within the company. The database tests need a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import secrets
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402

ANSWER = ("openid", "lab:read", "ghosts:send", "ghosts:answer")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class NoAccountIds(T.DatabaseCase):
    def send(self, method, path, body=None, sub=OWNER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=ANSWER)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        self.seen.append((method, path, answer[0], json.dumps(answer[1]) if isinstance(answer[1], (dict, list)) else ""))
        return answer[0], answer[1]

    def test_no_route_answers_with_an_account_id(self):
        self.seen = []
        ref = lambda sub: S.person_ref(self.config.tenants["bromigos"].id, sub)  # noqa: E731
        # Lines: the change answers (the bug: a lead's change answered with the raw account), the reads, an undo.
        self.send("POST", "/v1/t/bromigos/lines/Audit/lead", {"schema": 1, "person_id": ref(MEMBER)})
        status, added = self.send("POST", "/v1/t/bromigos/lines/Audit/members", {"schema": 1, "person_id": ref(OWNER), "action": "add"})
        self.assertEqual(status, 200, added)
        self.assertEqual((added["person_id"], added["lead_id"]), (ref(OWNER), ref(MEMBER)))
        self.send("POST", f"/v1/t/bromigos/lines/Audit/changes/{added['change_id']}/undo", {"schema": 1})
        self.send("GET", "/v1/t/bromigos/lines")
        self.send("GET", "/v1/t/bromigos/lines/Audit")
        # People.
        self.send("POST", "/v1/me/presence", {"device": "d1", "surface": "phone", "active": True}, sub=MEMBER)
        self.send("GET", "/v1/t/bromigos/people")
        # Pages: made and changed by people, its versions, its live read, comments, shares, a group, a review.
        body = {"schema": 1, "key": secrets.token_hex(16), "name": "audit-page", "title": "Audit page",
                "widgets": [{"id": "n", "kind": "note", "title": "Note", "options": {"text": "Hello."}}]}
        status, made = self.send("POST", "/v1/t/bromigos/pages", body, sub=MEMBER)
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        self.send("POST", "/v1/t/bromigos/pages", {**body, "key": secrets.token_hex(16), "page": pid, "title": "Audit page, again"})
        for path in (f"/v1/t/bromigos/pages/{pid}", f"/v1/t/bromigos/pages/{pid}/live", f"/v1/t/bromigos/pages/{pid}/versions/1", "/v1/t/bromigos/pages",
                     f"/v1/t/bromigos/pages/{pid}/card"):
            self.send("GET", path)
        self.send("POST", f"/v1/t/bromigos/pages/{pid}/comments", {"schema": 1, "key": secrets.token_hex(16), "body": "Looks right"}, sub=MEMBER)
        self.send("GET", f"/v1/t/bromigos/pages/{pid}/comments")
        self.send("POST", f"/v1/t/bromigos/pages/{pid}/share", {"schema": 1, "with": "company"}, sub=MEMBER)
        self.send("GET", "/v1/t/bromigos/page-shares")
        self.send("GET", "/v1/t/bromigos/pages/shared-with-me", sub=VIEWER)
        self.send("POST", "/v1/t/bromigos/page-groups", {"schema": 1, "key": secrets.token_hex(16), "name": "audit", "title": "Audit", "kind": "set",
                                                         "pages": [pid]}, sub=MEMBER)
        self.send("GET", "/v1/t/bromigos/page-groups")
        self.send("POST", f"/v1/t/bromigos/pages/{pid}/shown", {"schema": 1, "key": secrets.token_hex(16)}, sub=MEMBER)
        self.send("GET", f"/v1/t/bromigos/pages/{pid}/shown")
        self.send("POST", f"/v1/t/bromigos/pages/{pid}/delete", {"schema": 1}, sub=MEMBER)
        self.send("GET", "/v1/t/bromigos/pages/deleted")
        self.assertGreater(len(self.seen), 20)
        for method, path, status, text in self.seen:
            for sub in (OWNER, MEMBER, VIEWER):
                self.assertNotIn(sub, text, f"{method} {path} ({status}) carries an account id")

    def test_the_handle_replaces_the_account_in_any_shape(self):
        tenant = self.config.tenants["bromigos"]
        answer = S.no_account_ids((200, {"by": {"kind": "person", "id": OWNER, "for": "x"}, "who": MEMBER, "list": [{"kind": "person", "id": VIEWER}],
                                         "other": "sub-not-a-member"}), ["", "v1", "t", "bromigos", "pages"], self.config, self.store)[1]
        self.assertEqual(answer["by"], {"kind": "person", "for": "x", "person_id": S.person_ref(tenant.id, OWNER), "name": self.store.person_name(tenant, OWNER)})
        self.assertEqual(answer["who"], S.person_ref(tenant.id, MEMBER))
        self.assertEqual(answer["other"], "sub-not-a-member")
        self.assertEqual(S.no_account_ids((200, {"sub": OWNER}), ["", "v1", "me"], self.config, self.store)[1], {"sub": OWNER}, "a person's own /v1/me stays")


if __name__ == "__main__":
    unittest.main()
