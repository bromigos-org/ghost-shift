"""VECTOR joins the calls its seat is invited to (meetjoins.py; docs/desk.md,
"Joining by the calendar"): a Meet event with the seat among its guests
starts the desk through the desk starter a few minutes before it begins,
once per event, one call at a time; a cancelled, moved or declined event is
never joined, and a desk already in it is told to end the call; the join is
spent once at the ticket. On synthetic calendar events; GitHub and Google
are fakes. No network.

    python3 -m unittest discover -s broker/tests -p test_meet_joins.py -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import deskstarter  # noqa: E402
import google_desk as gd  # noqa: E402
import meetjoins  # noqa: E402
from test_desk_starter import REPO, FakeGitHub, FakeRelay  # noqa: E402

SEAT = "agent@example.com"
MEET = "https://meet.google.com/abc-mnop-xyz"
# 2026-12-08 13:00 in Los Angeles is 21:00 UTC.
START = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc).timestamp()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def event(uid="founders-call", start=START, minutes=60, guests=((SEAT, "needsAction"), ("nick@example.com", "accepted")), meet=MEET,
          status="confirmed", **more) -> dict:
    out = {"id": uid + "_x", "iCalUID": uid + "@google.com", "status": status, "summary": "Founders call",
           "start": {"dateTime": iso(start)}, "end": {"dateTime": iso(start + minutes * 60)},
           "attendees": [{"email": e, "responseStatus": r} for e, r in guests]}
    if meet:
        out["hangoutLink"] = meet
    out.update(more)
    return out


@dataclass
class Site:
    seat: str = SEAT
    join_before: int = 3
    time_zone: str = "America/Los_Angeles"
    calendars: dict = field(default_factory=lambda: {"main": "primary", "founders": "c_founders@group.calendar.google.com",
                                                     "clients": "c_clients@group.calendar.google.com"})
    customer_calendars: frozenset = frozenset({"clients"})


class FakeGoogle:
    """The parts of GoogleDesk the keeper uses: its sites, whether signed in,
    the meeting agent's accounts and a calendar's events."""

    def __init__(self):
        self.sites = {"example": Site()}
        self.calendars = {"primary": [event()], "c_founders@group.calendar.google.com": [], "c_clients@group.calendar.google.com": []}
        self.read, self.fail = [], set()

    def signed_in(self, business, account="default"):
        return True

    def granted(self, business, wanted=None, meeting_agent=False):
        return ("default",)

    def _events(self, folder, calendar, begin, end):
        self.read.append(calendar)
        if calendar in self.fail:
            raise gd.GoogleError("unavailable")
        return [dict(e) for e in self.calendars[calendar]]


class Joins(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        app = os.path.join(self.dir.name, "apps", "example")
        os.makedirs(app)
        for name, value in (("github_app_id", b"123456"), ("github_app_private_key", b"a stand-in: the JWT is faked")):
            with open(os.path.join(app, name), "wb") as handle:
                handle.write(value)
        self.now = START - 3600
        self.github, self.relay, self.lines = FakeGitHub(), FakeRelay(), []
        self.starter = deskstarter.DeskStarter({"example": (REPO, "main")}, os.path.join(self.dir.name, "apps"), self.relay,
                                               log=lambda **f: self.lines.append(f), send=self.github, clock=lambda: self.now,
                                               jwt=lambda app_id, key, now: "eyJhb.jwt.sig")
        self.google = FakeGoogle()
        self.joins = self.keeper()

    def keeper(self):
        return meetjoins.MeetJoins(self.google, self.starter, clock=lambda: self.now, log=lambda **f: self.lines.append(f),
                                   state_dir=self.dir.name)

    def at(self, ts):
        self.now = ts
        self.joins.next_read.clear()
        self.joins.once()

    def dispatched(self):
        return [c[3]["inputs"] for c in self.github.dispatches()]

    def the_join(self, uid="founders-call", start=START):
        return meetjoins.join_id("example", uid + "@google.com", start)

    # ---- when

    def test_an_invited_meet_call_starts_the_desk_three_minutes_before_once(self):
        self.at(START - 3600)
        self.assertEqual(self.dispatched(), [], "not an hour before")
        self.at(START - 181)
        self.assertEqual(self.dispatched(), [], "not before its minutes")
        self.at(START - 180)
        self.assertEqual(self.dispatched(), [{"date": "2026-12-08", "meet": MEET, "join": self.the_join()}])
        for later in (START - 120, START, START + 600):
            self.at(later)
        self.assertEqual(len(self.dispatched()), 1, "once per event")
        # the call's date is the business's: 13:00 in Los Angeles
        self.assertEqual(self.joins.upcoming("example")[0]["state"], "dispatched")

    def service(self, *meets):
        """The business's desk as an always-on service; with Meet codes, tried out on those calls alone."""
        self.starter.services = self.starter.prepares = {"example"}
        self.starter.named = {"example": frozenset(meets)} if meets else {}

    def workflows(self):
        return [c[1].split("/workflows/")[1].split("/")[0] for c in self.github.dispatches()]

    def test_the_always_on_desks_call_is_prepared_once(self):
        """Until 2026-12-16 `preparing` was taken for a failure: desk-prepare.yml was dispatched again every two minutes."""
        self.service()
        for at in (START - 180, START - 50, START + 80, START + 300):
            self.at(at)
        self.assertEqual(self.workflows(), ["desk-prepare.yml"])
        self.assertEqual(self.joins.upcoming("example")[0]["state"], "dispatched")
        self.assertTrue(self.starter.prepared("example", self.the_join()))
        self.assertEqual(self.starter.offer("example")["meet"], MEET)

    def test_its_page_is_made_ahead_and_vector_still_joins_minutes_before(self):
        """2026-12-26: a tenth of the runs waited over four minutes for a runner, and the call begins three minutes after this one starts."""
        self.service()
        ahead = 180 + meetjoins.PAGE_AHEAD_SECONDS
        self.at(START - ahead - 1)
        self.assertEqual(self.workflows(), [])
        self.assertAlmostEqual(self.joins._until_due("example", self.now), 1, delta=1, msg="and woken for it")
        self.at(START - ahead)
        self.assertEqual(self.workflows(), ["desk-prepare.yml"])
        self.assertTrue(self.starter.prepared("example", self.the_join()))
        self.at(START - 181)
        self.assertIsNone(self.starter.offer("example"), "its page is there; the desk isn't shown the call yet")
        self.at(START - 180)
        offer = self.starter.offer("example")
        self.assertEqual((offer["id"], offer["end"]), (self.the_join(), int(self.joins.joins["example"][self.the_join()]["end"])))
        # A workflow's desk has no such run: it starts when it did.
        self.starter.prepares = set()
        self.assertEqual(self.joins._ahead("example", MEET), 180)

    def test_a_cancelled_call_is_taken_back_from_the_always_on_desk(self):
        self.service()
        self.at(START - 180)
        self.assertTrue(self.starter.prepared("example", self.the_join()))
        self.google.calendars["primary"] = [event(status="cancelled")]
        self.at(START - 100)
        self.assertIsNone(self.starter.offer("example"))

    def test_tried_out_it_takes_its_named_call_and_the_workflow_every_other(self):
        self.service(MEET.rsplit("/", 1)[1])
        self.at(START - 180)
        self.assertEqual(self.workflows(), ["desk-prepare.yml"])
        self.assertTrue(self.starter.offered(self.the_join()), "no workflow run may spend it")
        self.service("zzz-zzzz-zzz")
        self.google.calendars["primary"] = [event(), event(uid="another", start=START + 7200)]
        self.starter.consume("example", self.the_join())
        self.at(START + 7200 - 180)
        self.assertEqual(self.workflows(), ["desk-prepare.yml", "desk.yml"])
        self.assertFalse(self.starter.offered(self.the_join("another", START + 7200)))

    def test_the_keeper_wakes_at_the_minute_a_join_is_due(self):
        self.now = START - 3000
        wait = self.joins.once()
        self.assertEqual(wait, meetjoins.POLL_SECONDS, "far from the call: the calendar every five minutes")
        self.now = START - 600
        self.joins.next_read.clear()
        self.assertEqual(self.joins.once(), meetjoins.SOON_SECONDS, "near the call: read every minute, for a cancellation")
        self.now = START - 200
        self.assertAlmostEqual(self.joins.once(), 20, delta=1, msg="and woken at the minute it is due")

    def test_the_minutes_before_are_the_business_s_own(self):
        self.google.sites["example"].join_before = 10
        self.at(START - 600)
        self.assertEqual(len(self.dispatched()), 1)

    def test_a_call_found_late_is_still_joined_but_not_in_its_last_minutes(self):
        self.at(START + 1200)
        self.assertEqual(len(self.dispatched()), 1, "twenty minutes in: joined")
        self.github.calls.clear()
        self.google.calendars["primary"] = [event(uid="short", start=START + 3000, minutes=10)]
        self.at(START + 3000 + 6 * 60)
        self.assertEqual(self.dispatched(), [], "four minutes left: not joined")
        self.assertIn("missed", [j["state"] for j in self.joins.upcoming("example")])

    # ---- which events

    def test_only_meet_calls_the_seat_is_invited_to_and_has_not_declined(self):
        self.google.calendars["primary"] = [
            event(uid="not-invited", guests=(("nick@example.com", "accepted"),)),
            event(uid="declined", guests=((SEAT, "declined"),)),
            event(uid="no-meet", meet=""),
            event(uid="zoom", meet="https://zoom.us/j/123"),
            event(uid="cancelled", status="cancelled"),
            {**event(uid="all-day"), "start": {"date": "2026-12-08"}, "end": {"date": "2026-12-09"}},
            event(uid="upper", guests=(("Agent@Example.com", "accepted"),)),
        ]
        self.at(START - 60)
        self.assertEqual([i["join"] for i in self.dispatched()], [self.the_join("upper")])

    def test_a_meet_link_in_the_conference_data_counts(self):
        self.google.calendars["primary"] = [event(meet="", conferenceData={"entryPoints": [{"entryPointType": "video", "uri": MEET}]})]
        self.at(START - 60)
        self.assertEqual(self.dispatched()[0]["meet"], MEET)

    def test_a_shared_calendar_is_read_but_never_a_customer_s(self):
        self.google.calendars["primary"] = []
        self.google.calendars["c_founders@group.calendar.google.com"] = [event(uid="on-shared")]
        self.google.calendars["c_clients@group.calendar.google.com"] = [event(uid="on-clients")]
        self.at(START - 60)
        self.assertEqual([i["join"] for i in self.dispatched()], [self.the_join("on-shared")])
        self.assertNotIn("c_clients@group.calendar.google.com", self.google.read)

    def test_the_same_event_on_two_calendars_is_one_join(self):
        self.google.calendars["c_founders@group.calendar.google.com"] = [event()]
        self.at(START - 60)
        self.assertEqual(len(self.dispatched()), 1)

    def test_no_seat_no_reads(self):
        self.google.sites["example"].seat = ""
        self.at(START - 60)
        self.assertEqual((self.google.read, self.dispatched()), ([], []))

    def test_a_business_without_the_desk_starter_says_so_once_and_starts_nothing(self):
        self.joins.starter = None
        self.at(START - 60)
        self.at(START)
        self.assertEqual([line for line in self.lines if line.get("result") == "no_desk_starter"].__len__(), 1)
        self.assertEqual(self.dispatched(), [])

    # ---- cancelled

    def test_a_call_cancelled_before_its_time_is_never_joined(self):
        self.at(START - 3600)
        self.google.calendars["primary"] = [event(status="cancelled")]
        self.at(START - 60)
        self.assertEqual(self.dispatched(), [])
        self.assertEqual(self.joins.upcoming("example")[0]["state"], "cancelled")

    def test_a_call_gone_from_the_calendar_is_cancelled(self):
        self.at(START - 3600)
        self.google.calendars["primary"] = []
        self.at(START - 60)
        self.assertEqual(self.dispatched(), [])

    def test_a_failed_read_cancels_nothing(self):
        self.at(START - 3600)
        self.google.calendars["primary"] = []
        self.google.fail = {"c_founders@group.calendar.google.com"}
        self.at(START - 60)
        self.assertEqual(self.joins.upcoming("example")[0]["state"], "dispatched")
        self.assertEqual(len(self.dispatched()), 1, "it was due, and nothing said it was cancelled")

    def test_a_moved_call_is_joined_at_its_new_time_only(self):
        self.at(START - 3600)
        self.google.calendars["primary"] = [event(start=START + 3600)]
        self.at(START - 60)
        self.assertEqual(self.dispatched(), [])
        self.at(START + 3600 - 60)
        self.assertEqual([i["join"] for i in self.dispatched()], [self.the_join(start=START + 3600)])

    def test_the_seat_taken_off_or_declining_cancels(self):
        self.at(START - 3600)
        self.google.calendars["primary"] = [event(guests=((SEAT, "declined"),))]
        self.at(START - 60)
        self.assertEqual(self.dispatched(), [])

    def test_cancelled_after_the_dispatch_its_ticket_is_refused(self):
        self.at(START - 120)
        join = self.dispatched()[0]["join"]
        self.google.calendars["primary"] = []
        self.at(START - 60)
        self.assertFalse(self.starter.consume("example", join))

    def test_cancelled_while_the_desk_is_in_it_the_desk_is_told_to_end_the_call(self):
        self.at(START - 120)
        join = self.dispatched()[0]["join"]
        self.assertTrue(self.starter.consume("example", join), "the run's ticket spends it")
        self.assertFalse(self.starter.consume("example", join), "once")
        self.now = START + 60
        self.assertIsNone(self.starter.desk_asks("example"), "the desk asks, nothing to stop yet")
        self.google.calendars["primary"] = [event(status="cancelled")]
        self.at(START + 90)
        self.assertEqual(self.starter.desk_asks("example"), join)
        self.assertTrue(self.starter.desk_stopping("example", join))
        self.assertEqual(self.relay.said, [], "a join is the broker's own: nothing is said to the store")

    # ---- one call at a time

    def test_two_calls_at_once_the_second_waits_for_the_desk(self):
        self.google.calendars["primary"] = [event(uid="first"), event(uid="second", start=START + 900)]
        self.at(START - 60)
        first = self.dispatched()[0]["join"]
        self.starter.consume("example", first)
        self.now = START + 800
        self.starter.desk_asks("example")
        self.at(START + 900 - 60)
        self.assertEqual(len(self.dispatched()), 1, "the desk is in the first call")
        self.at(START + 900 + 120)
        self.assertEqual(len(self.dispatched()), 2, "the first call's desk stopped asking: the second is joined")

    # ---- kept across a restart

    def test_a_restart_never_dispatches_a_join_twice(self):
        self.at(START - 120)
        self.joins = self.keeper()
        self.at(START)
        self.assertEqual(len(self.dispatched()), 1)
        with open(os.path.join(self.dir.name, meetjoins.STATE_NAME), encoding="utf-8") as handle:
            kept = handle.read()
        for word in ("Founders call", "nick@example.com", SEAT):
            self.assertNotIn(word, kept, "no title, no guest is kept")

    def test_github_refusing_the_dispatch_tries_again_later(self):
        self.github.dispatch = 422
        self.at(START - 120)
        self.github.dispatch = 204
        self.at(START - 60)
        self.assertEqual(len(self.dispatched()), 1, "retry waits its two minutes")
        self.at(START)
        self.assertEqual(len(self.dispatched()), 2)
        self.assertEqual(self.joins.upcoming("example")[0]["state"], "dispatched")

    def test_no_title_address_or_link_in_a_log_line(self):
        self.at(START - 120)
        text = json.dumps(self.lines)
        for word in ("Founders call", "nick@example.com", SEAT, MEET):
            self.assertNotIn(word, text)

    # ---- what the shift doctor reads (meetjoins.observed, the observe answer's `desk_calls`; 2026-12-11:
    # NORTHWIND's founders' call had no desk and nothing said so)

    def test_a_call_whose_desk_took_its_ticket_is_joined(self):
        self.at(START - 120)
        join = self.dispatched()[0]["join"]
        self.assertTrue(self.starter.consume("example", join))
        self.now = START + 1200
        block = meetjoins.observed(self.joins, self.google, "example", True, self.now)
        self.assertEqual(block["joins"], "on")
        self.assertTrue(block["seat"] and block["desk"])
        self.assertEqual([(i["join"], i["state"], i["taken"]) for i in block["items"]], [(join, "dispatched", True)])
        # Kept across a restart.
        self.joins = self.keeper()
        self.assertTrue(meetjoins.observed(self.joins, self.google, "example", True, self.now)["items"][0]["taken"])

    def test_a_dispatched_call_no_desk_took_says_so(self):
        """The dispatch went out, but no desk run took the ticket (the runner pool, the workflow, a refused prepare)."""
        self.at(START - 120)
        join = self.dispatched()[0]["join"]
        self.now = START + 1200
        items = meetjoins.observed(self.joins, self.google, "example", True, self.now)["items"]
        self.assertEqual([(i["join"], i["taken"]) for i in items], [(join, False)])

    def test_a_call_not_begun_or_older_than_a_day_is_not_listed(self):
        self.at(START - 120)
        self.assertEqual(meetjoins.observed(self.joins, self.google, "example", True, START - 60)["items"], [])
        self.assertEqual(meetjoins.observed(self.joins, self.google, "example", True, START + 25 * 3600)["items"], [])

    def test_no_seat_or_no_keeper_is_off(self):
        self.google.sites["example"].seat = ""
        block = meetjoins.observed(self.joins, self.google, "example", True, START)
        self.assertEqual((block["seat"], block["joins"], block["items"]), (False, "off", []))
        self.google.sites["example"].seat = SEAT
        self.assertEqual(meetjoins.observed(None, self.google, "example", True, START)["joins"], "off")

    def test_why_the_joins_do_not_run(self):
        self.google.signed_in = lambda business, account="default": False
        self.at(START - 120)
        self.assertEqual(meetjoins.observed(self.joins, self.google, "example", True, START)["joins"], "not_signed_in")


class Config(unittest.TestCase):
    BASE = {"own_domains": ["example.com"], "time_zone": "America/Los_Angeles"}

    def parse(self, meet):
        return gd.parse_google_config(json.dumps({"businesses": {"example": {**self.BASE, "meet": meet}}}), {"example"})["example"]

    def test_the_seat_is_one_of_the_business_s_own_addresses(self):
        site = self.parse({"seat": SEAT, "join_minutes_before": 5})
        self.assertEqual((site.seat, site.join_before), (SEAT, 5))
        self.assertEqual((self.parse({}).seat, self.parse({}).join_before), ("", 3))
        for bad in ({"seat": "agent@example.org"}, {"seat": "Agent@example.com"}, {"seat": "agent"}, {"join_minutes_before": 0},
                    {"join_minutes_before": 16}, {"join_minutes_before": True}):
            with self.assertRaises(gd.GoogleConfigError, msg=bad):
                self.parse(bad)


class Ticket(unittest.TestCase):
    def test_the_ticket_takes_a_join_or_a_request_and_nothing_else(self):
        read = broker.Broker._ticket_desk_request
        for good in ("dsr_" + "a" * 24, "dsj_" + "b" * 24, ""):
            self.assertEqual(read(json.dumps({"desk_request": good}).encode()), good)
        for bad in ("dsx_" + "a" * 24, "dsj_" + "B" * 24, "dsj_short"):
            self.assertIsNone(read(json.dumps({"desk_request": bad}).encode()))


class SeatOnTheSeries(unittest.TestCase):
    """The founders' series carry the seat (meetjoins.py `seat_check`): a
    founders' call series without it is the owner's question, once per series,
    through the event tickets; never a silent failure, never a title logged."""

    def setUp(self):
        import eventtickets  # beside the broker
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = START - 2 * 86400
        self.lines, self.rang = [], []
        self.google = FakeGoogle()
        self.google.sites["example"].meeting_codes = ("abc-mnop-xyz",)
        bare = [("nick@example.com", "accepted")]
        self.google.calendars["primary"] = [event(start=START + d * 7 * 86400, guests=bare, recurringEventId="series1",
                                                  htmlLink="https://www.google.com/calendar/event?eid=abc") for d in (0, 1)]
        self.starter = type("Starter", (), {"repos": {"example": (REPO, "main")}})()
        self.tickets = eventtickets.EventTickets()
        self.wakes = type("Wakes", (), {"ring": lambda _s, business, why: self.rang.append((business, why))})()

    def keeper(self):
        return meetjoins.MeetJoins(self.google, self.starter, clock=lambda: self.now, log=lambda **f: self.lines.append(f),
                                   state_dir=self.dir.name, tickets=self.tickets, wakes=self.wakes)

    def pending(self):
        return self.tickets.pending("example", self.now)["tickets"]

    def test_a_series_without_the_seat_is_asked_once(self):
        keeper = self.keeper()
        self.assertEqual(keeper.seat_check("example", self.now), 1, "two instances of one series: one question")
        (ticket,) = self.pending()
        self.assertEqual((ticket["source"], ticket["start"]), ("meet-seat", True))
        self.assertEqual(ticket["ticket"]["kind"], "message-out", "a reserved kind: the owner's lane, the question first")
        self.assertEqual(ticket["ticket"]["repo"], REPO.rsplit("/", 1)[-1])
        self.assertIn(SEAT, ticket["ticket"]["why"])
        self.assertNotIn("Founders call", json.dumps(ticket), "the event's own words never go into the ticket")
        self.assertEqual(self.rang, [("example", "event")])
        self.assertEqual(keeper.seat_check("example", self.now + 60), 0, "asked once")
        self.assertEqual(self.keeper().seat_check("example", self.now + 120), 0, "a restart does not ask again")
        self.assertEqual(len(self.pending()), 1)
        logged = json.dumps(self.lines)
        for word in ("Founders call", SEAT, "nick@example.com", "meet.google.com", "eid="):
            self.assertNotIn(word, logged)
        self.assertIn("seat_missing", logged)

    def test_the_ticket_is_of_the_shared_shape(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        from agentlib import ticketshape
        item, _repo, problems = ticketshape.check(meetjoins.seat_ticket(SEAT, "abc-mnop-xyz", "agents", "https://www.google.com/calendar/event?eid=x"))
        self.assertIsNotNone(item, problems)
        self.assertEqual(problems, [], "every optional field kept")

    def test_a_series_with_the_seat_is_left_alone_and_losing_it_again_asks_again(self):
        keeper = self.keeper()
        for e in self.google.calendars["primary"]:
            e["attendees"].append({"email": SEAT, "responseStatus": "accepted"})
        self.assertEqual(keeper.seat_check("example", self.now), 0)
        self.assertEqual(self.pending(), [])
        for e in self.google.calendars["primary"]:
            e["attendees"][-1]["responseStatus"] = "declined"
        self.assertEqual(keeper.seat_check("example", self.now), 1, "declined is not invited")
        for e in self.google.calendars["primary"]:
            e["attendees"][-1]["responseStatus"] = "accepted"
        self.assertEqual(keeper.seat_check("example", self.now), 0)
        self.assertEqual(keeper.asked["example"], {}, "a series with the seat again is forgotten")

    def test_other_calls_and_a_business_without_codes_are_not_asked_about(self):
        self.google.calendars["primary"] = [event(meet="https://meet.google.com/zzz-zzzz-zzz", guests=[("nick@example.com", "accepted")])]
        self.assertEqual(self.keeper().seat_check("example", self.now), 0, "not a founders' call")
        self.google.sites["example"].meeting_codes = ()
        self.google.calendars["primary"] = [event(guests=[("nick@example.com", "accepted")])]
        self.google.read.clear()
        self.assertEqual(self.keeper().seat_check("example", self.now), 0, "no codes: nothing to check")
        self.assertEqual(self.google.read, [], "and nothing read")

    def test_the_keepers_pass_checks_the_series_every_six_hours(self):
        keeper = self.keeper()
        keeper.once()
        self.assertEqual(len(self.pending()), 1)
        reads = len(self.google.read)
        self.now += 3600
        keeper.next_read.clear()
        keeper.once()
        self.assertEqual(len(self.google.read) - reads, 2, "an hour later: the joins' read only, not the series check")


if __name__ == "__main__":
    unittest.main()
