"""A company's people (docs/sessions.md, "People"): names, roles, here or
last seen, for anyone in the company and never across companies. The
database tests need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER  # noqa: E402

READ = ("openid", "lab:read")
ANSWER = ("openid", "lab:read", "ghosts:answer")


class RefTest(unittest.TestCase):
    def test_a_persons_handle_is_stable_never_their_account_and_differs_by_company(self):
        a = S.person_ref("tnt_" + "a" * 26, "sub-1")
        self.assertEqual(a, S.person_ref("tnt_" + "a" * 26, "sub-1"))
        self.assertRegex(a, r"^prs_[0-9a-hjkmnp-tv-z]{26}$")
        self.assertNotIn("sub-1", a)
        self.assertNotEqual(a, S.person_ref("tnt_" + "b" * 26, "sub-1"))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PeopleTest(T.DatabaseCase):
    def send(self, method, path, body=None, sub=OWNER, scp=READ):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def test_the_companys_people_for_anyone_in_it_never_across(self):
        self.send("POST", "/v1/me/presence", {"device": "pixel-1", "surface": "phone", "active": True}, sub=MEMBER, scp=ANSWER)
        status, listed = self.send("GET", "/v1/t/bromigos/people", sub=VIEWER)
        self.assertEqual(status, 200, listed)
        roles = [p["role"] for p in listed["people"]]
        self.assertEqual(roles, sorted(roles, key=["owner", "member", "viewer"].index), "owners first")
        member = next(p for p in listed["people"] if p["role"] == "member")
        self.assertEqual(member["presence"], {"state": "here", "surface": "phone"})
        self.assertNotIn(MEMBER, json.dumps(listed), "never an account id")
        self.assertTrue(next(p for p in self.send("GET", "/v1/t/bromigos/people")[1]["people"] if p["role"] == "owner")["me"])
        self.assertEqual(self.send("GET", "/v1/t/bromigos/people", sub=OUTSIDER)[0], 404, "another company's people: as for a stranger")
        # Gone: last seen, kept as one row and overwritten, never a history.
        self.send("POST", "/v1/me/presence", {"device": "pixel-1", "surface": "phone", "active": False}, sub=MEMBER, scp=ANSWER)
        member = next(p for p in self.send("GET", "/v1/t/bromigos/people")[1]["people"] if p["role"] == "member")
        self.assertEqual((member["presence"]["state"], member["presence"]["surface"]), ("away", "phone"))
        self.assertIn("last_seen", member["presence"])
        self.send("POST", "/v1/me/presence", {"device": "mac", "surface": "desktop", "active": True}, sub=MEMBER, scp=ANSWER)
        with self.store.pool.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM person_seen WHERE sub = %s", (MEMBER,)).fetchone()[0], 1, "one row a person")

    def test_a_company_may_show_away_without_a_time(self):
        self.send("POST", "/v1/me/presence", {"device": "pixel-2", "surface": "phone", "active": True}, sub=MEMBER, scp=ANSWER)
        self.send("POST", "/v1/me/presence", {"device": "pixel-2", "surface": "phone", "active": False}, sub=MEMBER, scp=ANSWER)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/people/policy", {"schema": 1, "show_times": False}, sub=MEMBER, scp=ANSWER)[0], 403)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/people/policy", {"schema": 1, "show_times": False})[0], 403, "an interactive sign-in")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/people/policy", {"schema": 1, "show_times": False}, scp=ANSWER)[1]["show_times"], False)
        listed = self.send("GET", "/v1/t/bromigos/people")[1]
        member = next(p for p in listed["people"] if p["role"] == "member")
        self.assertEqual((listed["show_times"], member["presence"]), (False, {"state": "away"}))
        self.send("POST", "/v1/t/bromigos/people/policy", {"schema": 1, "show_times": True}, scp=ANSWER)


if __name__ == "__main__":
    unittest.main()
