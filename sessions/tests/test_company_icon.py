"""The company's icon (docs/sessions.md, "The company's icon"; EXAMPLE-797):
an owner sets it (a PNG, WebP or JPEG, its bytes held to its type, at most
256 KiB) or takes it off; members read it as {content_type, data, updated_at,
etag}, with If-None-Match answered 304; none set is 404 (screens draw the
letter). Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, VIEWER  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 40
ANSWER = ("openid", "lab:read", "ghosts:answer")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Icon(T.DatabaseCase):
    def call(self, method, body=None, sub=None, scp=("openid", "lab:read"), headers=None):
        token = KEYS.token(sub=sub, scp=scp) if sub else KEYS.token(scp=scp)
        answer = self.reader.handle(method, "/v1/t/bromigos/icon", {"authorization": f"Bearer {token}", **(headers or {})}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer

    def test_set_read_cache_and_take_off(self):
        self.assertEqual(self.call("GET")[0], 404, "none set: the letter")
        status, made = self.call("POST", {"content_type": "image/png", "data": base64.b64encode(PNG).decode()}, scp=ANSWER)[:2]
        self.assertEqual((status, made["status"]), (200, "set"), made)
        answer = self.call("GET", sub=MEMBER)
        status, icon, heads = answer[0], answer[1], answer[2]
        self.assertEqual(status, 200, icon)
        self.assertEqual((icon["content_type"], base64.b64decode(icon["data"]), icon["etag"]), ("image/png", PNG, made["etag"]))
        self.assertTrue(icon["updated_at"])
        self.assertEqual(heads["ETag"], f'"{made["etag"]}"')
        self.assertEqual(self.call("GET", headers={"if-none-match": f'"{made["etag"]}"'})[0], 304, "the desktop's disk copy is current")
        self.assertEqual(self.call("GET", sub=VIEWER)[0], 404, "members read it")
        status, gone = self.call("POST", {"remove": True}, scp=ANSWER)[:2]
        self.assertEqual((status, gone["status"]), (200, "removed"))
        self.assertEqual(self.call("GET")[0], 404)

    def test_only_an_owner_and_only_a_real_image(self):
        png = base64.b64encode(PNG).decode()
        self.assertEqual(self.call("POST", {"content_type": "image/png", "data": png}, sub=MEMBER, scp=ANSWER)[0], 403, "an owner sets it")
        self.assertEqual(self.call("POST", {"content_type": "image/png", "data": png})[0], 403, "an interactive sign-in's ghosts:answer")
        for body in ({"content_type": "image/svg+xml", "data": base64.b64encode(b"<svg/>").decode()},
                     {"content_type": "image/jpeg", "data": png},                          # a PNG named a JPEG
                     {"content_type": "image/png", "data": "not base64!"},
                     {"content_type": "image/png", "data": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * (300 * 1024)).decode()},
                     {"content_type": "image/png", "data": png, "url": "https://x"}):
            self.assertEqual(self.call("POST", body, scp=ANSWER)[0], 400, body.get("content_type"))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ByVector(T.DatabaseCase):
    def test_vectors_desk_sets_it_and_a_ghost_may_not(self):
        self.post([T.fleet_event(key="7901/1", anchor="github:42#7901")])
        body = json.dumps({"content_type": "image/png", "data": base64.b64encode(PNG).decode()}).encode()

        def grant(as_):
            headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": "github:42#7901",
                       "session-run": "9.1", "session-as": as_}
            return self.writer.handle("POST", "/v1/ghost/icon", headers, "192.0.2.5", body)

        self.assertEqual(grant("ghost")[0], 403)
        status, made = grant("vector")[:2]
        self.assertEqual((status, made["status"]), (200, "set"), made)
        token = KEYS.token()
        status, icon = self.reader.handle("GET", "/v1/t/bromigos/icon", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")[:2]
        self.assertEqual((status, icon["content_type"]), (200, "image/png"))


if __name__ == "__main__":
    unittest.main()
