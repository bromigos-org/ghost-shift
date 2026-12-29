"""A recap for a founder who missed a call (docs/meetings.md, "A recap for
a founder who missed the call"; sessions/calls.py `call.missed`): the
relay writes who missed the call, by name; the notice maker gives each of
them one card opening the call's page, in fixed words, and never a second
one for the same call; a name that is nobody's, or a founder who was in
the call, gets nothing.

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN), like the other store tests."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import sessions as S  # noqa: E402
import calls  # noqa: E402
import test_sessions as T  # noqa: E402
from test_outbound import out_config  # noqa: E402
from test_sessions import DSN, MEMBER, OWNER, DatabaseCase  # noqa: E402

RECORD = "rec-29"


def missed(whom, record=RECORD, date="2026-11-29") -> dict:
    payload = {"record": record, "whom": whom}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "call.missed", "session": {"anchor": f"call:{date}", "kind": "call", "title": f"Founders' call of {date}"},
            "occurred_at": "2026-11-29T21:00:00Z", "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "call", "key": f"call/{date}/missed/{record}/{digest}", "url": "https://github.com/acme/control/issues/90"},
            "class": "index", "payload": payload}


class Check(unittest.TestCase):
    def test_what_is_refused(self):
        tenant = S.Tenant("bromigos", "t", (), dict(S.DEFAULT_RETENTION))
        relay = S.Writer("broker", "relay", "/w", ("bromigos",))
        found = S.check_event(missed(["Nick"]), tenant, relay)
        self.assertIsNone(calls.check_payload(found.type, found.payload, found.anchor, found.key))
        other = missed(["Nick"])
        other["source"]["key"] = other["source"]["key"].replace(f"/{RECORD}/", "/rec-30/")
        found = S.check_event(other, tenant, relay)
        self.assertEqual(calls.check_payload(found.type, found.payload, found.anchor, found.key), "call_missed_key_names_another_call")
        found = S.check_event(missed(["nick@example.com"]), tenant, relay)
        self.assertEqual(calls.check_payload(found.type, found.payload, found.anchor, found.key), "call_missed_not_valid", "a name, never an address")

    def test_the_words_are_fixed(self):
        self.assertEqual(S.because_line("missed_call", {}, date="2026-11-29"), "You missed the founders' call of 2026-11-29: its recap is on its page")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Notices(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = out_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.tenant = cls.config.tenants["bromigos"]

    def cards(self, sub):
        return [n for n in self.store.notices([self.tenant], {sub}, 0, limit=1000)["notices"] if "/missed/" in n["collapse_key"]]

    def test_the_founder_who_missed_it_gets_one_card_and_nobody_else_does(self):
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None)
        maker.process(self.tenant)
        status, answer = self.post([missed(["Nick", "nobody-here"])])
        self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"), answer)
        maker.process(self.tenant)
        [card] = self.cards(OWNER)
        self.assertEqual(card["because"], "You missed the founders' call of 2026-11-29: its recap is on its page")
        self.assertEqual(card["open"], f"/c/bromigos/s/{answer['receipts'][0]['session_id']}", "it opens the call's page")
        self.assertEqual(self.cards(MEMBER), [], "a founder who was in the call is never told")
        # The same call again, with another list (a later digest): no second card.
        status, answer = self.post([missed(["Nick", MEMBER])])
        self.assertEqual(status, 200, answer)
        maker.process(self.tenant)
        self.assertEqual(len(self.cards(OWNER)), 1, "one card per founder and call")
        self.assertEqual(len(self.cards(MEMBER)), 1, "named this time, so told once")
        # Another call is another card.
        self.post([missed(["Nick"], record="rec-30", date="2026-11-30")])
        maker.process(self.tenant)
        self.assertEqual(len(self.cards(OWNER)), 2)


if __name__ == "__main__":
    unittest.main()
