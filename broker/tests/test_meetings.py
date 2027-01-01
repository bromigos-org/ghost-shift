"""Meetings (docs/google.md, "Meetings"; docs/mail.md, "Meetings"): free
slots from the calendars' busy time, by code; a hold with a Meet link on the
business's own calendar that tells nobody outside; the outside guests'
invitation only behind the founders' `outside` switch; and a meeting from a
mail thread for the lead's keeper, its guests from the thread's headers.
Google is a stand-in; nothing here reaches it.

    python3 -m unittest discover -s broker/tests -p test_meetings.py
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402
import test_broker  # noqa: E402
from test_google import CONFIG, FakeGoogle, desk, write_credentials  # noqa: E402
from test_mail_desk import FakeGmail, mailbox, message  # noqa: E402

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 11, 29, 16, 0, tzinfo=LA).timestamp()       # a Sunday afternoon; the stand-in desk's clock


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def busy_answer(body, busy):
    asked = json.loads(body)
    return {"kind": "calendar#freeBusy", "calendars": {item["id"]: {"busy": busy.get(item["id"], [])} for item in asked["items"]}}


class Slots(unittest.TestCase):
    def test_free_slots_by_code(self):
        begin = datetime(2026, 11, 29, tzinfo=LA)
        busy = [(datetime(2026, 11, 30, 9, tzinfo=LA), datetime(2026, 11, 30, 10, 15, tzinfo=LA)),
                (datetime(2026, 12, 1, 9, tzinfo=LA), datetime(2026, 12, 1, 17, tzinfo=LA))]
        slots = gd.free_slots(busy, begin, begin + timedelta(days=4), datetime.fromtimestamp(NOW, LA), 30)
        self.assertEqual([(a.strftime("%a %H:%M"), b.strftime("%H:%M")) for a, b in slots],
                         [("Mon 10:30", "11:00"), ("Mon 11:00", "11:30"), ("Mon 11:30", "12:00"), ("Wed 09:00", "09:30"), ("Wed 09:30", "10:00"),
                          ("Wed 10:00", "10:30")], "no weekend, nothing busy, three a day, the half hour")
        late = gd.free_slots([], begin + timedelta(days=1), begin + timedelta(days=2), datetime(2026, 11, 30, 15, 50, tzinfo=LA), 60)
        self.assertEqual([a.strftime("%H:%M") for a, _b in late], [], "from an hour from now, ending by five")
        self.assertEqual(len(gd.free_slots([], begin, begin + timedelta(days=14), datetime.fromtimestamp(NOW, LA), 15)), gd.MAX_SLOTS)


class CalendarFake(FakeGoogle):
    def __init__(self):
        super().__init__()
        self.busy = {"primary": [{"start": "2026-11-30T17:00:00Z", "end": "2026-11-30T18:30:00Z"}]}   # Monday 9:00 to 10:30 in Los Angeles

    def __call__(self, method, url, headers, body, timeout):
        if method == "POST" and url.startswith(gd.CALENDAR + "/freeBusy"):
            self.calls.append((method, url, dict(headers), body))
            return self.ok(busy_answer(body, self.busy))
        return super().__call__(method, url, headers, body, timeout)


class Hold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = CalendarFake()
        self.desk = desk(fake=self.fake, directory=self.tmp.name, now=NOW)
        self.n = 0

    def act(self, op, desk_=None, **args):
        self.n += 1
        return (desk_ or self.desk).act("example", op, args, f"k{self.n}", "run-7.1")

    def test_free_slots_read_busy_time_only(self):
        free = self.desk.read("example", "free_slots", {"days": 3, "minutes": 45, "calendars": ["main"]})
        self.assertEqual(free["slots"][0], {"start": "2026-11-30T10:30:00-08:00", "end": "2026-11-30T11:15:00-08:00"})
        (call,) = [c for c in self.fake.calls if "freeBusy" in c[1]]
        self.assertEqual(json.loads(call[3])["items"], [{"id": "primary"}], "free/busy: times only, never an event's words")
        for bad in ({"minutes": 5}, {"minutes": True}, {"days": 30}, {"calendars": ["nowhere"]}, {"hours": [0, 24]}):
            with self.assertRaises(gd.Refusal, msg=bad):
                self.desk.read("example", "free_slots", bad)

    def test_a_hold_tells_nobody_outside_and_the_invite_waits_for_the_switch(self):
        made = self.act("meeting_hold", title="Meeting: programs", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00",
                        guests=["Programs@Vendor.example", "ann@example.com"])
        self.assertEqual((made["meet"], made["guests_waiting"], made["attendees"], made["undo"]),
                         ("https://meet.google.com/new-meet-ing", 1, 1, "event_cancel"))
        sent = self.fake.events["primary"][-1]
        self.assertEqual(sent["query"], {"sendUpdates": "none", "conferenceDataVersion": "1"})
        self.assertEqual(sent["attendees"], [{"email": "ann@example.com"}], "only the business's own people on the hold")
        self.assertEqual(sent["extendedProperties"], {"private": {"ghosts_guests": "programs@vendor.example"}})
        self.assertIn("1 guest outside the company not invited yet", sent["description"])
        with self.assertRaises(gd.Refusal) as caught:
            self.act("meeting_invite", event_id=made["id"])
        self.assertEqual(caught.exception.why, "outside_switch_off", "an invitation is outward: the founders' switch")
        on = copy.deepcopy(CONFIG)
        on["businesses"]["example"]["outside"] = True
        opened = desk(on, self.fake, self.tmp.name, now=NOW)
        invited = self.act("meeting_invite", opened, event_id=made["id"])
        self.assertEqual(invited["invited"], 1)
        self.assertEqual(sent["query"], {"sendUpdates": "all", "conferenceDataVersion": "1"})
        self.assertEqual([p["email"] for p in sent["attendees"]], ["ann@example.com", "programs@vendor.example"])
        self.assertEqual(sent["extendedProperties"]["private"]["ghosts_guests"], "")
        with self.assertRaises(gd.Refusal) as caught:
            self.act("meeting_invite", opened, event_id=made["id"])
        self.assertIn("no guests waiting", caught.exception.why)
        for bad in ({"guests": "a@b.example"}, {"guests": ["not an address"]}, {"guests": [f"p{n}@x.example" for n in range(21)]}, {"attendees": ["a@b.example"]}):
            with self.assertRaises(gd.Refusal, msg=bad):
                self.act("meeting_hold", title="x", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00", **bad)


class VectorAttends(Hold):
    """docs/desk.md, "Joining by the calendar": a hold has VECTOR's seat among its own people by default when the company names
    one, so its desk joins the call by itself; `vector: false` leaves it off; asked for without a seat, refused."""

    def seated(self):
        on = copy.deepcopy(CONFIG)
        on["businesses"]["example"].setdefault("meet", {})["seat"] = "agent@example.com"
        return desk(on, self.fake, self.tmp.name, now=NOW)

    def test_the_seat_is_a_guest_by_default(self):
        made = self.act("meeting_hold", self.seated(), title="Sync", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00",
                        guests=["ann@example.com"])
        self.assertTrue(made["vector"])
        sent = self.fake.events["primary"][-1]
        self.assertEqual(sent["attendees"], [{"email": "ann@example.com"}, {"email": "agent@example.com"}])
        self.assertEqual(sent["query"]["sendUpdates"], "none", "one of the company's own: nobody is mailed, no switch")

    def test_vector_false_leaves_it_off_and_no_seat_adds_nothing(self):
        made = self.act("meeting_hold", self.seated(), title="Sync", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00",
                        guests=["ann@example.com"], vector=False)
        self.assertFalse(made["vector"])
        self.assertEqual(self.fake.events["primary"][-1]["attendees"], [{"email": "ann@example.com"}])
        made = self.act("meeting_hold", title="Sync", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00", guests=["ann@example.com"])
        self.assertFalse(made["vector"])

    def test_asked_for_without_a_seat_or_not_a_bool_is_refused(self):
        with self.assertRaises(gd.Refusal) as caught:
            self.act("meeting_hold", title="x", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00", vector=True)
        self.assertIn("no seat for VECTOR", caught.exception.why)
        with self.assertRaises(gd.Refusal):
            self.act("meeting_hold", self.seated(), title="x", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00", vector="yes")


class MeetingGmail(FakeGmail):
    """The mail stand-in, with a program's thread and the calendar's free/busy and events."""

    def __init__(self):
        super().__init__()
        notice = "We received your application. If you have questions, write to programs@vendor.example."
        self.messages["a00000000000000a"] = message("a00000000000000a", "a00000000000000a", "Programs <no-reply@vendor.example>", "Re: Application",
                                                    plain=notice)
        self.messages["a00000000000000c"] = message("a00000000000000c", "a00000000000000a", "Ann Lee <ann@vendor.example>", "Re: Application",
                                                    plain="Happy to talk.")
        self.messages["a00000000000000c"]["payload"]["headers"][1] = {"name": "To", "value": "Nick <nick@example.com>, Bo <bo@partner.example>"}
        self.threads["a00000000000000a"] = ["a00000000000000a", "a00000000000000c"]
        self.events = []

    def __call__(self, method, url, headers, body, timeout):
        if url.startswith(gd.CALENDAR):
            self.calls.append((method, url, dict(headers), body))
            if url.startswith(gd.CALENDAR + "/freeBusy"):
                return self.ok(busy_answer(body, {}))
            made = dict(json.loads(body), id=f"evtmail{len(self.events):05d}", htmlLink="https://www.google.com/calendar/event?eid=m",
                        hangoutLink="https://meet.google.com/abc-defg-hij", query=dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)))
            self.events.append(made)
            return self.ok(made)
        return super().__call__(method, url, headers, body, timeout)


class FromMail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = MeetingGmail()
        sites = gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"], "time_zone": "America/Los_Angeles",
                                                                               "mail": {"read": True}}}}), {"example"})
        self.desk = md.MailDesk(gd.GoogleDesk(sites, self.tmp.name, send=self.fake, monotonic=lambda: 1000.0, clock=lambda: NOW))

    def propose(self, **args):
        return self.desk.act("example", "meeting_propose", {"thread_id": "a00000000000000a", "key": "keeper/meet/0001", **args})

    def test_a_meeting_from_a_thread(self):
        with self.assertRaises(gd.Refusal) as caught:
            self.propose()
        self.assertIn("not handed to the keeper", caught.exception.why)
        self.desk.read("example", "mail_thread", {"thread_id": "a00000000000000a"})
        made = self.propose(minutes=30)
        self.assertEqual((made["start"], made["end"], made["guests_waiting"], made["meet"]),
                         ("2026-11-30T09:00:00-08:00", "2026-11-30T09:30:00-08:00", 2, "https://meet.google.com/abc-defg-hij"))
        self.assertEqual(len(made["other_slots"]), 3)
        (event,) = self.fake.events
        self.assertEqual(event["query"]["sendUpdates"], "none", "nobody outside is told")
        self.assertEqual(event["extendedProperties"]["private"]["ghosts_guests"], "ann@vendor.example,bo@partner.example",
                         "the thread's outside people from its headers: never a no-reply, never ours")
        self.assertEqual(event["summary"], "Meeting: Application")
        self.assertIn("https://mail.google.com/mail/u/0/#all/a00000000000000a", event["description"])
        self.assertTrue(self.propose(minutes=30)["again"], "keyed: once")
        self.assertEqual(len(self.fake.events), 1)
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "meeting_propose", {"thread_id": "a00000000000000a", "key": "keeper/meet/0002", "guests": ["x@evil.example"]})


class SpaceFake(CalendarFake):
    """Google that granted the space scope, with Meet's spaces and members
    (`spaces.create`, `spaces.members.create`)."""

    def __init__(self, scope=True, refuse=None):
        super().__init__()
        self.scope, self.refuse, self.spaces, self.members = scope, refuse, [], []

    def __call__(self, method, url, headers, body, timeout):
        if url == gd.TOKEN_URL:
            status, head, raw = super().__call__(method, url, headers, body, timeout)
            answer = json.loads(raw)
            answer["scope"] = " ".join(gd.SCOPES if self.scope else [s for s in gd.SCOPES if s != gd.SPACE_SCOPE])
            return status, head, json.dumps(answer).encode()
        if method == "POST" and url == gd.MEET + "/spaces":
            self.calls.append((method, url, dict(headers), body))
            if self.refuse:
                return self.refuse, {}, b'{"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "Meet API has not been used"}}'
            self.spaces.append(json.loads(body))
            return self.ok({"name": "spaces/jQCFfuBOdN5z", "meetingUri": "https://meet.google.com/abc-trus-ted", "meetingCode": "abc-trus-ted",
                            "config": json.loads(body)["config"]})
        if method == "POST" and url.startswith(gd.MEET + "/spaces/") and url.endswith("/members"):
            self.calls.append((method, url, dict(headers), body))
            asked = json.loads(body)
            if asked["email"] == "gone@example.com":
                return 400, {}, b'{"error": {"code": 400, "status": "INVALID_ARGUMENT"}}'
            self.members.append((url.split("/")[-2], asked))
            return self.ok({"name": f"{url.split('/v2/')[1]}/m{len(self.members)}", **asked})
        status, head, raw = super().__call__(method, url, headers, body, timeout)
        return status, head, raw


class Spaces(unittest.TestCase):
    """A meeting the agents make has a Meet space of its own, Trusted, with
    the company's people as co-hosts and VECTOR's seat a member (docs/google.md,
    "A Meet space for each meeting"); without the scope, Calendar's own link."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.n = 0

    def desk_with(self, fake, seat=True):
        config = copy.deepcopy(CONFIG)
        if seat:
            config["businesses"]["example"]["meet"]["seat"] = "agent@example.com"
        return desk(config, fake, self.tmp.name, now=NOW)

    def act(self, desk_, op, **args):
        self.n += 1
        return desk_.act("example", op, args, f"s{self.n}", "run-7.1")

    def test_a_hold_gets_a_trusted_space_with_its_people_and_the_seat(self):
        fake = SpaceFake()
        made = self.act(self.desk_with(fake), "meeting_hold", title="Plan", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00",
                        guests=["ann@example.com", "gone@example.com", "programs@vendor.example"])
        self.assertEqual(fake.spaces, [{"config": {"accessType": "TRUSTED", "entryPointAccess": "ALL"}}])
        self.assertEqual([m for _s, m in fake.members], [{"email": "ann@example.com", "role": "COHOST"}, {"email": "agent@example.com"}],
                         "the company's own people co-host, the seat is a member, an outside guest never is")
        sent = fake.events["primary"][-1]
        self.assertEqual(sent["conferenceData"], {"conferenceId": "abc-trus-ted", "conferenceSolution": {"key": {"type": "hangoutsMeet"}},
                                                  "entryPoints": [{"entryPointType": "video", "uri": "https://meet.google.com/abc-trus-ted",
                                                                   "label": "meet.google.com/abc-trus-ted"}]})
        self.assertNotIn("createRequest", json.dumps(sent))
        self.assertEqual((made["meet_space"], made["members"], made["members_failed"], made["seat_member"]), ("trusted", 2, 1, True))
        self.assertEqual(sent["query"], {"sendUpdates": "none", "conferenceDataVersion": "1"}, "a hold still tells nobody")

    def test_an_event_with_meet_gets_one_too_and_one_without_meet_none(self):
        fake = SpaceFake()
        desk_ = self.desk_with(fake)
        made = self.act(desk_, "event_create", calendar="founders", title="Follow-up", start="2026-12-03T10:00:00-08:00",
                        end="2026-12-03T10:30:00-08:00", attendees=["a@example.com"], meet=True)
        self.assertEqual((made["meet_space"], made["seat_member"]), ("trusted", True))
        plain = self.act(desk_, "event_create", calendar="founders", title="Focus", start="2026-12-03T11:00:00-08:00", end="2026-12-03T11:30:00-08:00")
        self.assertNotIn("meet_space", plain)
        self.assertEqual(len(fake.spaces), 1, "no space for an event without Meet")

    def test_without_the_scope_calendars_own_link_and_it_says_why(self):
        fake = SpaceFake(scope=False)
        made = self.act(self.desk_with(fake), "meeting_hold", title="Plan", start="2026-11-30T10:30:00-08:00", end="2026-11-30T11:00:00-08:00",
                        guests=["ann@example.com"])
        self.assertEqual((made["meet"], made["meet_space"]), ("https://meet.google.com/new-meet-ing", "not_granted"))
        self.assertIn("createRequest", fake.events["primary"][-1]["conferenceData"])
        self.assertEqual(fake.spaces, [])
        self.assertFalse([c for c in fake.calls if c[1].startswith(gd.MEET)], "Meet is not asked without the scope")

    def test_meet_refusing_the_space_falls_back_and_says_so(self):
        fake = SpaceFake(refuse=403)
        made = self.act(self.desk_with(fake, seat=False), "meeting_hold", title="Plan", start="2026-11-30T10:30:00-08:00",
                        end="2026-11-30T11:00:00-08:00")
        self.assertEqual((made["meet"], made["meet_space"], made["meet_space_reason"]), ("https://meet.google.com/new-meet-ing", "refused", "forbidden"))
        self.assertIn("createRequest", fake.events["primary"][-1]["conferenceData"])

    def test_the_sign_in_asks_for_the_space_scope(self):
        self.assertIn(gd.SPACE_SCOPE, gd.SCOPES)
        self.assertIn("meet.googleapis.com", gd.HOSTS)


if __name__ == "__main__":
    unittest.main()
