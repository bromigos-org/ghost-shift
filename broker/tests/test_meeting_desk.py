"""A founder's new meeting from the app (google_desk.py MeetingDesk; docs/google.md, "A new
meeting from the app"): the broker says what the lab can do, takes the asks from
the store as the relay, makes one meeting for each on the asker's own calendar,
and says how it went. Google and the store are stand-ins; nothing here reaches
either.

    python3 -m unittest discover -s broker/tests -p test_meeting_desk.py
"""

import copy
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import test_broker  # noqa: E402
from test_google import CONFIG, desk, write_credentials  # noqa: E402
from test_meetings import NOW, CalendarFake  # noqa: E402

m = gd.MeetingDesk
SEAT, ANN, OFFICE = "agent@example.com", "ann@example.com", "office@example.com"
RID = "mtr_" + "a" * 24


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Google(CalendarFake):
    """The calendar stand-in, taking an event's own id as Google does: twice is 409. `lose` makes that many events and answers 503."""

    def __init__(self):
        super().__init__()
        self.lose = self.down = 0
        self.who = {"sub": "1234567890", "email": ANN, "email_verified": True}

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if url == gd.USERINFO:
            self.calls.append((method, url, dict(headers), body))
            return self.ok(self.who)
        if method == "POST" and parts.path.endswith("/calendars/primary/events"):
            asked = json.loads(body)
            if self.down:
                self.down -= 1
                self.calls.append((method, url, dict(headers), body))
                return 503, {}, b"{}"
            if any(e["id"] == asked.get("id") for e in self.events["primary"]):
                self.calls.append((method, url, dict(headers), body))
                return 409, {}, b'{"error":{"errors":[{"reason":"duplicate"}]}}'
            status, answered, data = super().__call__(method, url, headers, body, timeout)
            if asked.get("id"):
                self.events["primary"][-1]["id"] = asked["id"]
                data = json.dumps({**json.loads(data), "id": asked["id"]}).encode()
            if self.lose:
                self.lose -= 1
                return 503, {}, b"{}"
            return status, answered, data
        return super().__call__(method, url, headers, body, timeout)

    def mine(self):
        return [e for e in self.events["primary"] if e["id"].startswith("mtr")]


class Store:
    def __init__(self):
        self.asked, self.said, self.labs, self.status, self.deaf = [], [], [], 200, 0

    def __call__(self, method, path, business, body=None):
        assert method == "POST" and business == "example", (method, business)
        if path == "/v1/calendar/requests/take":
            self.labs.append(body["lab"])
            return self.status, {"schema": 1, "requests": copy.deepcopy(self.asked)} if self.status == 200 else None
        rid = re.fullmatch(r"/v1/calendar/requests/(mtr_[0-9a-f]{24})/state", path).group(1)
        if self.deaf and body["state"] != "carried":
            self.deaf -= 1
            return 0, None
        self.said.append((rid, body))
        for request in self.asked:
            if request["request_id"] == rid:
                request["state"] = body["state"]
        self.asked = [r for r in self.asked if r["state"] in ("queued", "carried")]
        return 200, {"schema": 1}


def record(rid=RID, kind="meeting", **more):
    ask = {"title": "Plan the week", "start": "2026-11-30T10:30:00-08:00", "end": "2026-11-30T11:00:00-08:00", "guests": []} if kind == "meeting" else \
        {"day": "2026-11-30", "days": 1, "minutes": 30}
    r = {"v": 1, "tenant": "example", "request_id": rid, "kind": kind, "given_by": "acct_owner", "role": "owner", "given_at": "2026-11-30T00:00:00Z",
         "expires_at": "2026-11-30T00:10:00Z", "connection": "google.ann", "account": ANN, "ask": ask}
    r.update(more)
    return r


class MeetingDesk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.account("example", OFFICE)
        self.account("example@ann", ANN)
        self.account("example@vector", SEAT)
        self.google, self.store, self.lines, self.now = Google(), Store(), [], NOW
        self.config = copy.deepcopy(CONFIG)
        self.config["businesses"]["example"]["meet"].update(seat=SEAT, founders={"Bo": {"meet_users": ["users/1234567890"], "email": "bo@example.com"}})
        # the business's own calendars never decide where a founder's meeting goes
        self.config["businesses"]["example"]["calendars"] = {"founders": "c_founders@group.calendar.google.com", "sales": "c_sales@group.calendar.google.com"}
        self.new_broker()

    def account(self, folder, address, marked=True):
        write_credentials(self.tmp.name, folder)
        for name, value in (("account", address), ("customer_data", '{"none": true}' if marked else None)):
            path = os.path.join(self.tmp.name, folder, name)
            if value is None:
                if os.path.exists(path):
                    os.unlink(path)
                continue
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(value)

    def new_broker(self):
        """The broker started (again): nothing kept in memory."""
        self.desk = desk(self.config, self.google, self.tmp.name, now=NOW)
        self.meetings = m(self.desk, self.store, log=lambda **f: self.lines.append(f), clock=lambda: self.now)

    def queue(self, rec=None, state="queued", sig="ed25519:" + "A" * 86):
        rec = rec or record()
        self.store.asked = [{"request_id": rec["request_id"], "kind": rec["kind"], "state": state, "record": rec, "sig": sig}]

    def ask(self, **more):
        self.queue(record(ask={**record()["ask"], **more}))
        return self.meetings.once("example")

    # ---- what the lab can do

    def test_it_says_what_the_lab_can_do_and_never_a_credential(self):
        self.meetings.once("example")
        (lab,) = self.store.labs
        self.assertEqual(lab["accounts"], [{"connection": "google", "address": OFFICE, "marked": True}, {"connection": "google.ann", "address": ANN, "marked": True},
                                           {"connection": "google.vector", "address": SEAT, "marked": True}])
        self.assertEqual((lab["act"], lab["outside"], lab["seat"], lab["people"]), (True, False, SEAT, [{"name": "Bo", "address": "bo@example.com"}]))
        said = json.dumps(lab)
        for secret in ("client", "refresh", "token", "googleusercontent"):
            self.assertNotIn(secret, said)
        # the store's own check takes exactly this shape
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions"))
        self.addCleanup(sys.path.pop, 0)
        import meetingrequests
        self.assertTrue(meetingrequests.check_lab(lab))
        self.config["businesses"]["example"]["acts"] = ["event_create"]
        self.account("example@ann", ANN, marked=False)
        self.new_broker()
        self.meetings.once("example")
        self.assertFalse(self.store.labs[-1]["act"])
        self.assertIn({"connection": "google.ann", "address": ANN, "marked": False}, self.store.labs[-1]["accounts"])

    def test_an_older_store_is_left_alone_for_a_while(self):
        self.store.status = 404
        self.meetings.once("example")
        self.meetings.once("example")
        self.assertEqual(len(self.store.labs), 1)
        self.now += m.AWAY_SECONDS + 1
        self.meetings.once("example")
        self.assertEqual(len(self.store.labs), 2)

    # ---- one ask, one meeting

    def test_a_meeting_on_the_founders_own_calendar_with_the_seat_and_nobody_mailed(self):
        self.assertEqual(self.ask(guests=["bo@example.com", "guest@elsewhere.example"]), ["done"])
        (event,) = self.google.mine()
        self.assertEqual(event["id"], m.event_id("example", RID))
        self.assertEqual((event["summary"], event["start"]["dateTime"], event["end"]["dateTime"]), ("Plan the week", "2026-11-30T10:30:00-08:00", "2026-11-30T11:00:00-08:00"))
        self.assertEqual(event["query"], {"sendUpdates": "none", "conferenceDataVersion": "1"})
        self.assertEqual([p["email"] for p in event["attendees"]], ["bo@example.com", SEAT], "the outside guest is on no guest list")
        self.assertEqual(event["extendedProperties"], {"private": {"ghosts_guests": "guest@elsewhere.example"}})
        self.assertNotIn("ghosts", event["description"].lower(), "a founder's own meeting isn't the ghosts'")
        self.assertEqual([(rid, b["state"]) for rid, b in self.store.said], [(RID, "carried"), (RID, "done")])
        result = self.store.said[-1][1]["result"]
        self.assertEqual((result["people"], result["seat"], result["guests_waiting"]), (1, True, 1))
        self.assertRegex(result["meet"], r"^https://meet\.google\.com/")
        said = json.dumps(self.lines)
        for word in ("Plan the week", "elsewhere", "example.com", "meet.google", "A" * 86):
            self.assertNotIn(word, said)

    def test_it_acts_with_the_askers_own_sign_in(self):
        """Google's stand-in takes one refresh token, ann's: any other account's fails its own check."""
        for folder in ("example", "example@vector"):
            write_credentials(self.tmp.name, folder, refresh="1//another-accounts-" + "x" * 20)
        self.assertEqual(self.ask(), ["done"])
        self.assertEqual(len([c for c in self.google.calls if c[1] == gd.TOKEN_URL]), 1)

    def test_google_says_whose_sign_in_it_is_on_a_fresh_token(self):
        """The connection was signed in again by another person: the token kept from before is theirs no longer to use, nor the
        files' word enough."""
        self.desk._token("example@ann")
        self.assertEqual(self.ask(), ["done"])
        self.assertEqual(len([c for c in self.google.calls if c[1] == gd.TOKEN_URL]), 2, "never on the token kept from before")
        for who in ({"email": "bo@example.com"}, {"email_verified": False}, {"email": None}):
            self.google.who = {"sub": "1234567890", "email": ANN, "email_verified": True, **who}
            before = len(self.google.mine())
            self.queue(record("mtr_" + "c" * 24))
            self.assertEqual((self.meetings.once("example"), self.store.said[-1][1]["line"], len(self.google.mine())), (["refused"], m.NOT_THEIRS, before), who)

    def test_an_answer_lost_makes_no_second_meeting(self):
        self.google.lose = 1
        self.assertEqual(self.ask(), ["google_away"])
        self.assertEqual(self.store.said[-1][1]["state"], "carried")
        self.assertEqual(self.meetings.once("example"), [], "not at once")
        self.now += 6
        self.assertEqual(self.meetings.once("example"), ["done"])
        self.assertEqual(len(self.google.mine()), 1)

    def test_a_broker_started_again_finds_the_meeting(self):
        self.store.deaf = 1
        self.assertEqual(self.ask(), ["done_untold"])
        self.new_broker()
        self.assertEqual(self.meetings.once("example"), ["done"])
        self.assertEqual(len(self.google.mine()), 1)
        self.assertEqual(self.store.said[-1][1]["result"]["people"], 0)

    def test_two_tries_at_the_same_moment(self):
        """Google took another try's event between this one's look and its insert."""
        self.google.lose = 1
        self.ask()
        looks = []
        held = self.desk._held

        def first_look_misses(folder, event_id):
            looks.append(event_id)
            return None if len(looks) == 1 else held(folder, event_id)
        self.desk._held = first_look_misses
        self.now += 6
        self.assertEqual((self.meetings.once("example"), len(looks), len(self.google.mine())), (["done"], 2, 1))

    def test_one_deleted_since_stays_deleted(self):
        self.store.deaf = 1
        self.ask()
        self.google.mine()[0]["status"] = "cancelled"
        self.new_broker()
        self.assertEqual(self.meetings.once("example"), ["refused"])
        self.assertEqual((self.store.said[-1][1]["line"], len(self.google.mine())), (m.DELETED, 1))

    def test_google_away_is_asked_less_and_less_often(self):
        self.google.down = 100
        self.ask()
        tried = lambda: sum(1 for c in self.google.calls if c[0] == "POST" and "/events" in c[1])  # noqa: E731
        for _ in range(100):
            self.now += 5
            self.meetings.once("example")
        self.assertLess(tried(), 9)
        self.assertEqual([b["state"] for _r, b in self.store.said][:1], ["carried"])

    # ---- never as somebody else

    def test_only_the_askers_own_account(self):
        for rec, why in ((record(account="bo@example.com"), "another address than the connection holds"),
                         (record(connection="google.vector", account=SEAT), "VECTOR's seat"),
                         (record(connection="google.gone"), "a connection that isn't there"),
                         (record(connection="google", account=ANN), "the company's account under a founder's address")):
            self.queue(rec)
            self.assertEqual(self.meetings.once("example"), ["refused"], why)
            self.assertEqual(self.store.said[-1][1]["line"], m.NOT_THEIRS, why)
        # signed in again as another person since the ask
        self.account("example@ann", "bo@example.com")
        self.assertEqual(self.ask(), ["refused"])
        # an address outside the company's own domains
        self.account("example@ann", "ann@elsewhere.example")
        self.queue(record(account="ann@elsewhere.example"))
        self.assertEqual(self.meetings.once("example"), ["refused"])
        self.assertEqual(self.google.calls, [], "Google was never asked")

    def test_only_an_owners_own_ask_that_has_not_lapsed(self):
        for bad in ({"role": "member"}, {"given_by": ""}, {"tenant": "other"}, {"request_id": "mtr_" + "b" * 24}, {"v": 2}, {"expires_at": "2026-11-29T23:59:00Z"},
                    {"expires_at": None}, {"ask": {"title": "x"}}, {"ask": {**record()["ask"], "calendar": "founders"}}, {"connection": "github"}, {"account": None}):
            rec = record(**bad)
            self.store.asked = [{"request_id": RID, "kind": "meeting", "state": "queued", "record": rec, "sig": "ed25519:" + "A" * 86}]
            self.assertEqual(self.meetings.once("example"), ["refused"], bad)
        self.assertEqual(self.google.calls, [])

    def test_the_companys_settings_still_decide(self):
        self.config["businesses"]["example"]["acts"] = ["event_create"]
        self.new_broker()
        self.assertEqual(self.ask(), ["refused"])
        self.assertEqual(self.store.said[-1][1]["line"], m.ACT_OFF)
        self.config["businesses"]["example"].pop("acts")
        self.account("example@ann", ANN, marked=False)
        self.new_broker()
        self.assertEqual(self.ask(), ["refused"])
        self.assertEqual(self.store.said[-1][1]["line"], m.WORDS["customer_data_not_marked"])
        self.assertEqual(self.google.mine(), [])

    def test_with_the_outside_switch_on_it_still_invites_nobody_outside(self):
        self.config["businesses"]["example"]["outside"] = True
        self.new_broker()
        self.ask(guests=["guest@elsewhere.example"])
        (event,) = self.google.mine()
        self.assertEqual((event["query"]["sendUpdates"], [p["email"] for p in event["attendees"]]), ("none", [SEAT]))

    def test_a_ghost_cannot_name_an_event_id(self):
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "meeting_hold", {**record()["ask"], "event_id": m.event_id("example", RID)}, "k1", "run-7.1")
        for bad in ({"calendar": "founders"}, {"every": "week"}):
            with self.assertRaises(gd.Refusal):
                self.desk.act("example", "meeting_hold", {**record()["ask"], **bad}, "k2", m.CALLER, event_id=m.event_id("example", RID))
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "meeting_hold", record()["ask"], "k3", m.CALLER, event_id="chosen")

    # ---- free times

    def test_free_times_on_their_own_calendar(self):
        self.queue(record(kind="times"))
        self.assertEqual(self.meetings.once("example"), ["done"])
        result = self.store.said[-1][1]["result"]
        self.assertEqual(result["slots"][0], {"start": "2026-11-30T10:30:00-08:00", "end": "2026-11-30T11:00:00-08:00"})
        self.assertEqual(result["time_zone"], "America/Los_Angeles")
        (call,) = [c for c in self.google.calls if "freeBusy" in c[1]]
        self.assertEqual(json.loads(call[3])["items"], [{"id": "primary"}])
        self.assertEqual(self.google.mine(), [])

    def test_the_clock_of_the_tests(self):
        self.assertEqual(datetime.fromtimestamp(NOW, timezone.utc).isoformat(), "2026-11-30T00:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
