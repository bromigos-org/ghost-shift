"""Who missed a call (docs/meetings.md, "A recap for a founder who missed
the call"): the broker's call record says which founders the call's
calendar event invited were in it and which were not, from Meet's own list
of who joined, by signed-in Google user id only. An anonymous guest or a
phone line, a list too long to read whole, or no event for the call makes
it unsure, and then nobody is absent. Names only, never an address.
Against the synthetic stand-in for Google of test_meet_calls.py.

    python3 -m unittest discover -s broker/tests -v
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

import google_desk as gd  # noqa: E402
from test_google import desk, write_credentials  # noqa: E402
from test_meet_calls import MeetGoogle, meet_config  # noqa: E402

# The founders' call of the 29th (rec-29) invites a@example.com and b@example.com, and one outside guest.
FOUNDERS = {"nick": {"meet_users": ["users/1001"], "email": "a@example.com"},
            "jordan": {"meet_users": ["users/2002", "users/2003"], "email": "b@example.com"},
            "sam": {"meet_users": ["users/3003"], "email": "c@example.com"}}


class Roster(MeetGoogle):
    """Meet's participants of each call as given, a page at a time."""

    def __init__(self):
        super().__init__()
        self.roster, self.page_size = {}, 100

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        pieces = parts.path.split("/")
        if parts.netloc == "meet.googleapis.com" and len(pieces) == 5 and pieces[4] == "participants" and pieces[3] in self.roster:
            self.calls.append((method, url, dict(headers), body))
            query = dict(urllib.parse.parse_qsl(parts.query))
            start = int(query.get("pageToken") or 0)
            people = self.roster[pieces[3]]
            page = people[start:start + self.page_size]
            more = start + self.page_size < len(people)
            return self.ok({"participants": page, **({"nextPageToken": str(start + self.page_size)} if more else {})})
        return super().__call__(method, url, headers, body, timeout)


def signed_in(user, name="Someone"):
    return {"name": "conferenceRecords/rec-29/participants/p", "signedinUser": {"user": user, "displayName": name}}


class Attendance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = Roster()
        self.desk = desk(config=meet_config(founders=FOUNDERS), fake=self.fake, directory=self.tmp.name)

    def attendance(self):
        return self.desk.read("example", "meeting", {"record": "rec-29"})["meeting"]["attendance"]

    def test_a_present_founder_is_not_absent_and_an_invited_one_who_did_not_join_is(self):
        self.fake.roster["rec-29"] = [signed_in("users/1001", "Nick"), signed_in("users/9999", "Investor")]
        found = self.attendance()
        self.assertEqual(found, {"present": ["nick"], "absent": ["jordan"]}, "sam was not invited, so he did not miss it")
        self.assertNotIn("@", json.dumps(found), "names only, never an address")

    def test_any_of_a_founders_ids_counts(self):
        self.fake.roster["rec-29"] = [signed_in("users/1001"), signed_in("users/2003")]
        self.assertEqual(self.attendance(), {"present": ["jordan", "nick"], "absent": []})

    def test_a_display_name_alone_never_counts(self):
        # Someone joined as "Jordan" without signing in: it could be Jordan, so nobody is absent.
        self.fake.roster["rec-29"] = [signed_in("users/1001"), {"name": "p2", "anonymousUser": {"displayName": "Jordan"}}]
        self.assertEqual(self.attendance(), {"unsure": "unnamed_participant"})
        self.fake.roster["rec-29"] = [signed_in("users/1001"), {"name": "p3", "phoneUser": {"displayName": "Phone 1"}}]
        self.assertEqual(self.attendance(), {"unsure": "unnamed_participant"})

    def test_every_page_is_read_and_a_list_too_long_is_unsure(self):
        self.fake.page_size = 2
        self.fake.roster["rec-29"] = [signed_in(f"users/5{n:03d}") for n in range(5)] + [signed_in("users/2002")]
        self.assertEqual(self.attendance(), {"present": ["jordan"], "absent": ["nick"]})
        self.fake.roster["rec-29"] = [signed_in(f"users/5{n:03d}") for n in range(2 * gd.MEET_PAGES + 1)]
        self.assertEqual(self.attendance(), {"unsure": "too_many_participants"})

    def test_a_call_with_no_event_is_unsure(self):
        self.fake.events["primary"] = [e for e in self.fake.events["primary"] if e["id"] != "evtcall0001"]
        self.fake.roster["rec-29"] = [signed_in("users/1001")]
        self.assertEqual(self.attendance(), {"unsure": "no_event"})

    def test_off_without_founders(self):
        plain = desk(config=meet_config(), fake=Roster(), directory=self.tmp.name)
        self.assertNotIn("attendance", plain.read("example", "meeting", {"record": "rec-29"})["meeting"])

    # --- a founder by their own connection, and what the call calls them

    def test_a_founder_may_be_named_by_their_own_connection(self):
        asked = []

        def whose(business, connection):
            asked.append((business, connection))
            return "users/1001"
        founders = {"nick": {"connection": "default", "email": "a@example.com"}, "jordan": FOUNDERS["jordan"]}
        self.desk = desk(config=meet_config(founders=founders), fake=self.fake, directory=self.tmp.name)
        self.desk.whose = whose
        self.fake.roster["rec-29"] = [signed_in("users/1001", "Nick Example")]
        self.assertEqual(self.attendance(), {"present": ["nick"], "absent": ["jordan"]})
        self.assertEqual(asked, [("example", "default")], "Google says whose the connection is; no id is typed in")

    def test_a_connection_that_cannot_be_read_makes_nobody_absent(self):
        def whose(_business, _connection):
            raise gd.GoogleError("not_signed_in")
        self.desk = desk(config=meet_config(founders={"nick": {"connection": "default", "email": "a@example.com"}, "jordan": FOUNDERS["jordan"]}),
                         fake=self.fake, directory=self.tmp.name)
        self.desk.whose = whose
        self.fake.roster["rec-29"] = [signed_in("users/2002", "Jordan Example")]
        self.assertEqual(self.attendance(), {"unsure": "founder_unread"})
        self.desk.whose = None
        self.assertEqual(self.attendance(), {"unsure": "founder_unread"})

    def called(self):
        return self.desk.read("example", "meeting", {"record": "rec-29"})["meeting"].get("called")

    def test_the_name_the_call_uses_is_tied_to_the_founder(self):
        self.fake.roster["rec-29"] = [signed_in("users/1001", "Nick Example"), signed_in("users/9999", "Riley Guest")]
        self.assertEqual(self.called(), {"nick": ["Nick Example", "Nick"]})

    def test_a_first_name_someone_else_in_the_call_has_ties_nobody(self):
        self.fake.roster["rec-29"] = [signed_in("users/1001", "Nick Example"), {"name": "p2", "anonymousUser": {"displayName": "nick (phone)"}}]
        self.assertEqual(self.called(), {"nick": ["Nick Example"]})
        self.assertEqual(self.attendance(), {"unsure": "unnamed_participant"}, "who was there is proven all the same")

    def test_an_address_shown_as_a_name_is_never_passed_on(self):
        self.fake.roster["rec-29"] = [signed_in("users/1001", "a@example.com")]
        self.assertIsNone(self.called())
        self.fake.roster["rec-29"] = [signed_in("users/9999", "Nick Example")]
        self.assertIsNone(self.called(), "a guest of that name is not the founder")


class Config(unittest.TestCase):
    def parse(self, founders):
        return gd.parse_google_config(json.dumps(meet_config(founders=founders)), {"example"})["example"]

    def test_the_founders_parse(self):
        site = self.parse(FOUNDERS)
        self.assertEqual(site.founders["jordan"], (("users/2002", "users/2003"), "b@example.com"))
        self.assertEqual(self.parse({"nick": {"connection": "nick", "email": "a@example.com"}}).founders["nick"], (("=nick",), "a@example.com"))

    def test_what_is_refused(self):
        for bad in ({"nick": {"meet_users": ["1001"], "email": "a@example.com"}},
                    {"nick": {"meet_users": [], "email": "a@example.com"}},
                    {"nick": {"meet_users": ["users/1001"], "email": "nick@outside.example.net"}},
                    {"nick": {"meet_users": ["users/1001"], "email": "A@example.com"}},
                    {"nick": {"meet_users": ["users/1001"], "email": "a@example.com", "phone": "1"}},
                    {"nick": {"meet_users": ["users/1001"], "email": "a@example.com"}, "jo": {"meet_users": ["users/1001"], "email": "b@example.com"}},
                    {"nick": {"connection": "Not A Name", "email": "a@example.com"}},
                    {"nick": {"connection": "default", "meet_users": ["users/1001"], "email": "a@example.com"}},
                    {"nick": {"meet_users": ["=default"], "email": "a@example.com"}},
                    {"nick": {"connection": "default", "email": "a@example.com"}, "jo": {"connection": "default", "email": "b@example.com"}},
                    {"bad name": {"meet_users": ["users/1001"], "email": "a@example.com"}},
                    ["nick"]):
            with self.assertRaises(gd.GoogleConfigError, msg=bad):
                self.parse(bad)


if __name__ == "__main__":
    unittest.main()
