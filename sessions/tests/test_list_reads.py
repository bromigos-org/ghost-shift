"""Reading less (docs/sessions.md, "Reading less"): the session list
and the open questions answer with an ETag and a 304 when the reader's
If-None-Match names it, and the session list reads just the sessions a change
named (`ids`), in the list's own shape and with `over`. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS  # noqa: E402

from agentlib import sessionids as ids  # noqa: E402

LIST = "/v1/t/bromigos/sessions?limit=100"


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ListReads(T.DatabaseCase):
    def read(self, path, etag=None):
        headers = {"authorization": f"Bearer {KEYS.token()}"}
        if etag:
            headers["if-none-match"] = f'"{etag}"'
        return self.reader.handle("GET", path, headers, "192.0.2.2")

    def two(self):
        self.post([T.fleet_event(key="7101/1", anchor="github:42#7101"), T.fleet_event(key="7102/1", anchor="github:42#7102")])
        tenant = ids.tenant_id("bromigos")
        return ids.session_id(tenant, "github:42#7101"), ids.session_id(tenant, "github:42#7102")

    def test_an_unchanged_list_answers_304_and_a_change_a_new_tag(self):
        first, _ = self.two()
        status, listed, heads = self.read(LIST)
        self.assertEqual(status, 200, listed)
        tag = heads["ETag"].strip('"')
        self.assertTrue(tag)
        self.assertEqual(heads["Cache-Control"], "private, no-cache")
        status, body, again = self.read(LIST, tag)
        self.assertEqual((status, body, again["ETag"]), (304, b"", heads["ETag"]), "nothing changed: a header, no list")
        self.assertEqual(self.read(LIST, "someothertag")[0], 200)
        # one card moves: the list is new, with a new tag
        self.post([T.fleet_event(key="7101/2", anchor="github:42#7101", occurred_at="2026-11-28T10:05:00Z")])
        status, moved, heads2 = self.read(LIST, tag)
        self.assertEqual(status, 200)
        self.assertNotEqual(heads2["ETag"], heads["ETag"])
        self.assertIn(first, [r["session_id"] for r in moved["sessions"]])

    def test_the_open_questions_answer_304_when_unchanged(self):
        self.two()
        path = "/v1/t/bromigos/requests?state=open&limit=50"
        status, _, heads = self.read(path)
        self.assertEqual(status, 200)
        self.assertEqual(self.read(path, heads["ETag"].strip('"'))[0], 304)

    def test_ids_reads_just_the_named_sessions_in_the_lists_shape(self):
        first, second = self.two()
        status, whole, _ = self.read(LIST)
        self.assertEqual(status, 200)
        status, one, _ = self.read(f"/v1/t/bromigos/sessions?limit=100&ids={first}")
        self.assertEqual(status, 200, one)
        self.assertEqual([r["session_id"] for r in one["sessions"]], [first])
        row = next(r for r in whole["sessions"] if r["session_id"] == first)
        self.assertEqual(one["sessions"][0], {**row, "over": None}, "the same row as the whole list gives, and `over`: nothing says this work has ended")
        self.assertFalse([r["session_id"] for r in whole["sessions"] if "over" in r], "the whole list has no `over`")
        status, both, _ = self.read(f"/v1/t/bromigos/sessions?ids={first},{second}")
        self.assertEqual(sorted(r["session_id"] for r in both["sessions"]), sorted([first, second]))
        status, none, _ = self.read("/v1/t/bromigos/sessions?ids=ses_" + "0" * 26)
        self.assertEqual((status, none["sessions"]), (200, []), "a session not in the company: no row")

    def test_as_many_ids_as_the_list_promises_are_read_at_once(self):
        # Ten real ids are 309 characters: until 2026-12-22 the query's own limit of 300 refused them, so
        # VECTOR's bridge, which asks for ten, read each of them on its own instead.
        self.post([T.fleet_event(key=f"72{n:02}/1", anchor=f"github:42#72{n:02}") for n in range(S.LIST_IDS)])
        tenant = ids.tenant_id("bromigos")
        asked = [ids.session_id(tenant, f"github:42#72{n:02}") for n in range(S.LIST_IDS)]
        status, body, _ = self.read(f"/v1/t/bromigos/sessions?ids={','.join(asked)}")
        self.assertEqual(status, 200, body)
        self.assertEqual(sorted(r["session_id"] for r in body["sessions"]), sorted(asked))

    def test_ids_must_be_a_few_session_ids(self):
        first, _ = self.two()
        for bad in ("not-an-id", "req_" + "0" * 26, ",".join([first] * 11), f"{first},", ""):
            self.assertEqual(self.read(f"/v1/t/bromigos/sessions?ids={bad}")[0], 400, bad)


if __name__ == "__main__":
    unittest.main()
