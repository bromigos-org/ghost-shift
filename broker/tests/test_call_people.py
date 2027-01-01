"""Who in a live call is proven to be the company's (broker/callpeople.py;
docs/desk.md, "Who is in the call"): by the Google account they are signed in
with, never by their name. Against the stand-in for Google of
test_meet_attendance.py; no real call, no real account.

    python3 -m unittest discover -s broker/tests -p test_call_people.py -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import callpeople  # noqa: E402
import google_desk as gd  # noqa: E402
from test_google import desk, write_credentials  # noqa: E402
from test_meet_attendance import Roster  # noqa: E402
from test_meet_calls import meet_config  # noqa: E402

NOW = 1795996800.0
CODE = "abc-mnop-xyz"
PEOPLE = "/v1/session/desk/people"


def there(user=None, name="Someone", left=None, **more):
    entry = {"name": "conferenceRecords/live-1/participants/p", **more}
    if user:
        entry["signedinUser"] = {"user": user, "displayName": name}
    return {**entry, **({"latestEndTime": left} if left else {})}


class Google(Roster):
    """Roster, with each connection's own account: the sign-in in its folder
    says whose token it is, as Google's userinfo does."""

    def __init__(self):
        super().__init__()
        self.subs = {"refresh-nick": "1001", "refresh-sam": "2002"}
        self.tokens, self.asked, self.blind = {}, 0, set()
        self.records = [{"name": "conferenceRecords/live-1", "startTime": "2026-11-29T23:30:00Z"},
                        {"name": "conferenceRecords/rec-29", "startTime": "2026-11-29T20:00:00Z", "endTime": "2026-11-29T21:00:00Z"}]

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if url == gd.TOKEN_URL:
            form = dict(urllib.parse.parse_qsl(body.decode()))
            self.tokens[f"ya29.access-{form['refresh_token']}"] = form["refresh_token"]
            return self.ok({"access_token": f"ya29.access-{form['refresh_token']}", "expires_in": 3600})
        who = self.tokens.get(headers.get("Authorization", "").removeprefix("Bearer "))
        if url == callpeople.USERINFO:
            self.asked += 1
            return self.ok({"sub": self.subs[who], "email": "someone@example.com"}) if who in self.subs else (403, {}, b"{}")
        if parts.netloc == "meet.googleapis.com" and who in self.blind:
            return 403, {}, b'{"error": {"code": 403, "status": "PERMISSION_DENIED"}}'
        return super().__call__(method, url, headers, body, timeout)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sign_in("example", "refresh-nick")
        self.sign_in("example@sam", "refresh-sam")
        self.google = Google()
        self.desk = desk(config=meet_config(), fake=self.google, directory=self.tmp.name)
        self.at = 1000.0
        self.people = callpeople.CallPeople(self.desk, monotonic=lambda: self.at)

    def sign_in(self, folder, refresh):
        write_credentials(self.tmp.name, folder, refresh)
        with open(os.path.join(self.tmp.name, folder, "customer_data"), "w", encoding="utf-8") as handle:
            handle.write('{"none": true}')

    def read(self, *roster, code=CODE):
        self.google.roster["live-1"] = list(roster)
        self.at += 60
        return self.people.read("example", code)


class Proven(Case):
    def test_the_companys_people_by_their_account_never_by_their_name(self):
        found = self.read(there("users/1001", "Nick"), there("users/2002", "Sam R."), there("users/9999", "Nick"))
        self.assertEqual(found, {"read": True, "people": [{"name": "Nick", "company": True}, {"name": "Sam R.", "company": True},
                                                          {"name": "Nick", "company": False}]})

    def test_who_cannot_be_named_is_never_proven_and_never_left_out(self):
        found = self.read(there("users/1001", "Nick"), there(anonymousUser={"displayName": "Nick"}), there(phoneUser={"displayName": "+1 661 ***"}),
                          there(), "not a person", there("users/9998", "pat@example.net"))
        self.assertEqual(found["people"][1:], [{"name": "Nick", "company": False}, {"name": callpeople.PHONE, "company": False},
                                               {"name": callpeople.NO_NAME, "company": False}, {"name": callpeople.NO_NAME, "company": False},
                                               {"name": callpeople.NO_NAME, "company": False}])
        self.assertNotIn("661", json.dumps(found))
        self.assertNotIn("@", json.dumps(found))

    def test_who_has_left_is_not_in_the_call(self):
        found = self.read(there("users/1001", "Nick"), there("users/9999", "Pat", left="2026-11-29T23:40:00Z"))
        self.assertEqual([p["name"] for p in found["people"]], ["Nick"])

    def test_every_page_of_a_long_list_and_never_half_of_one(self):
        self.google.page_size = 2
        many = [there("users/1001", "Nick")] * 4 + [there("users/9999", "Pat")]
        self.assertEqual([p["company"] for p in self.read(*many)["people"]], [True] * 4 + [False])
        self.google.page_size = 1
        self.assertEqual(self.read(*many * 2), {"read": False, "why": "too_many_participants"})

    def test_only_a_call_that_is_on_with_that_code(self):
        self.google.records = self.google.records[1:]
        self.assertEqual(self.read(there("users/1001")), {"read": False, "why": "no_live_call"})
        self.google.records = [{"name": "conferenceRecords/live-1", "startTime": "2026-11-29T23:30:00Z", "code": "zzz-zzzz-zzz"}]
        self.assertEqual(self.read(there("users/1001")), {"read": False, "why": "no_live_call"})


class Connections(Case):
    def test_another_connection_reads_the_list_when_the_first_may_not(self):
        self.google.blind = {"refresh-nick"}
        self.assertEqual(self.read(there("users/1001", "Nick"))["people"], [{"name": "Nick", "company": True}])
        self.google.blind = {"refresh-nick", "refresh-sam"}
        self.assertFalse(self.read(there("users/1001", "Nick"))["read"], "nobody may read it: said, not guessed")

    def test_the_account_is_read_once_and_again_when_someone_signs_in_again(self):
        self.read(there("users/1001", "Nick"))
        self.read(there("users/1001", "Nick"))
        self.assertEqual(self.google.asked, 2, "once for each of the two connections")
        # Another person's account now sits behind that connection: the earlier one is the company's no more.
        self.google.subs["refresh-new"] = "3003"
        self.sign_in("example", "refresh-new")
        found = self.read(there("users/1001", "Nick"), there("users/3003", "Lee"))
        self.assertEqual([p["company"] for p in found["people"]], [False, True], "never learnt from the token the earlier sign-in left")

    def test_a_connection_whose_account_cannot_be_read_proves_nobody(self):
        del self.google.subs["refresh-sam"]
        self.assertEqual([p["company"] for p in self.read(there("users/1001", "Nick"), there("users/2002", "Sam"))["people"]], [True, False])

    def test_a_connection_not_marked_for_customer_data_is_not_used(self):
        os.unlink(os.path.join(self.tmp.name, "example@sam", "customer_data"))
        self.assertEqual([p["company"] for p in self.read(there("users/1001", "Nick"), there("users/2002", "Sam"))["people"]], [True, False])

    def test_one_answer_serves_the_asks_close_together(self):
        self.read(there("users/1001", "Nick"))
        before = len(self.google.calls)
        self.people.read("example", CODE)
        self.assertEqual(len(self.google.calls), before)

    def test_a_finished_call_gives_counts_alone(self):
        self.google.roster["rec-29"] = [there("users/1001", "Nick", left="2026-11-29T21:00:00Z"), there("users/9999", "Pat", left="2026-11-29T21:00:00Z")]
        self.assertEqual(self.people.counts("example", "rec-29", ("default",)), {"company": 1, "others": 1, "connections": 2, "unread": 0})
        self.google.blind = {"refresh-nick"}
        self.assertEqual(set(self.people.counts("example", "rec-29", ("default",))), {"why"})


class StubSessions:
    def __init__(self, grants):
        self.grants, self.config = grants, object()

    def outside(self, grant, what):
        """No run's words to close here (`SessionDesk.outside`)."""
        return True


class Route(Case):
    def setUp(self):
        super().setUp()
        grants = broker.SessionGrants()
        self.mine = grants.issue("example", "9001", "1", "call:2026-11-29", NOW + 3600, NOW, purpose=broker.DESK_PURPOSE)
        self.writer = grants.issue("example", "9002", "1", "ticket:1", NOW + 3600, NOW)
        self.lines = []
        self.port = broker.SessionPort(desk=StubSessions(grants), clock=lambda: NOW, log=lambda **f: self.lines.append(f), people=self.people)

    def ask(self, grant, body):
        return self.port.handle("POST", PEOPLE, {"authorization": f"Bearer {grant}"}, "192.0.2.10", json.dumps(body).encode())

    def test_the_desk_gets_names_and_yes_or_no_and_the_log_gets_counts(self):
        self.google.roster["live-1"] = [there("users/1001", "Nick"), there("users/9999", "Pat Visitor")]
        status, answer = self.ask(self.mine, {"schema": 1, "code": CODE})
        self.assertEqual((status, answer), (200, {"schema": 1, "read": True, "people": [{"name": "Nick", "company": True},
                                                                                        {"name": "Pat Visitor", "company": False}]}))
        line = self.lines[-1]
        self.assertEqual((line["route"], line["company"], line["others"]), ("desk_people", 1, 1))
        for word in ("1001", "9999", "Nick", "Pat", CODE, "@"):
            self.assertNotIn(word, json.dumps(self.lines), "never an id, a name or the call's code in the log")
        self.assertNotIn("1001", json.dumps(answer))

    def test_a_list_it_cannot_read_is_said(self):
        self.google.records = []
        self.assertEqual(self.ask(self.mine, {"code": CODE}), (200, {"schema": 1, "read": False, "why": "no_live_call"}))

    def test_a_desk_alone_with_a_meet_code_alone(self):
        self.assertEqual(self.ask(self.writer, {"code": CODE})[0], 404)
        self.assertEqual(self.ask("x" * 43, {"code": CODE})[0], 403)
        for body in ({}, {"code": "ABC-MNOP-XYZ"}, {"code": 'abc-mnop-xyz" OR'}, {"code": CODE, "business": "other"}, [CODE]):
            self.assertEqual(self.ask(self.mine, body)[0], 400, body)
        self.port.people = None
        self.assertEqual(self.ask(self.mine, {"code": CODE})[0], 404, "a broker without it has no such route")


if __name__ == "__main__":
    unittest.main()
