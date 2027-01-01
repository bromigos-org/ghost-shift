"""After a call: `on: call_ended` (docs/schedules.md, "After a call";
docs/meetings.md, "The wrap-up").

A wrap-up ran only at its daily time or when VECTOR's desk had been in the
call: on 2026-12-11 a founder's Meet call without the desk had its action
items filed only when a person started the wrap-up by hand. Now the calls
the tick already reads for `on: call` start a job once each, when the
event's end has passed by Meet's grace for its notes.

Fixtures only: made-up events.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import markers, meetingread, planner, schedevents, schedules

WRAPUP = ("---\nname: Call wrap-up\nwhen: daily 18:30\n{extra}kind: wrapup\ntools: [meeting-read, tracker-read]\nmodel: frontier\nfile_to: tracker\n"
          "may_file: 8\n---\nWrap up the founders' latest call.\n")
ENDED = "on:\n  call_ended:\n    grace: 60\nmax_per_hour: 3\n"


def job(extra=ENDED):
    return schedules.parse("call-wrapup", WRAPUP.format(extra=extra))


def event(ident="evtfounders01", ended=90, length=60, seat=False, founders=True, kind="call"):
    """A call whose event ended `ended` minutes before NOW (negative: still on)."""
    end = NOW - timedelta(minutes=ended)
    return {"id": ident, "start": markers.iso(end - timedelta(minutes=length)), "end": markers.iso(end), "kind": kind, "seat": seat, "founders": founders}


def ledger(gh, *entries):
    base = {"keys": [f"baseline/{schedevents.digest(job().on)}"], "started": False, "at": markers.iso(NOW - timedelta(days=1))}
    lines = [dict(base, nonce="0" * 16)] + [dict(e, nonce=f"{n + 1:016x}") for n, e in enumerate(entries)]
    gh.state_issue(schedevents.TITLE, 91, [fx.comment(schedevents.line("call-wrapup", 4000 + n, e), user=fx.ACTIONS_BOT) for n, e in enumerate(lines)])


def started(gh, calls, now=NOW, schedule=None):
    plan = planner.build_plan(fx.cfg(), gh, now, 2, [schedule or job()], events={"schema": 1, "calls": {"events": calls}})
    return [a for a in plan["actions"] if a["type"] == "schedule" and not a.get("late")], plan["schedules"][0]


class Trigger(unittest.TestCase):
    def test_the_trigger_is_strict_and_waits_meets_hour_by_default(self):
        self.assertEqual(job().on, {"call_ended": {"grace": 60}})
        self.assertEqual(schedevents.parse("call-wrapup", {"call_ended": {}})["call_ended"]["grace"], meetingread.DESK_GRACE_MINUTES,
                         "Meet's time to write its notes, as for the desk's")
        for bad in ("on:\n  call_ended:\n    grace: 5\n", "on:\n  call_ended:\n    grace: 600\n", "on:\n  call_ended:\n    grace: true\n",
                    "on:\n  call_ended:\n    before: 60\n", "on:\n  call_ended: 60\n"):
            with self.subTest(bad=bad), self.assertRaises(schedules.ScheduleError):
                job(bad)
        self.assertIn("a call ended 60 minutes ago", schedevents.words(job().on, 3, 12))

    def test_a_wrapup_starts_after_a_call_and_on_nothing_else(self):
        for other in ("on:\n  call:\n    before: 60\n", ENDED.replace("max_per_hour: 3\n", "") + "  call:\n    before: 60\n"):
            with self.subTest(other=other), self.assertRaises(schedules.ScheduleError):
                job(other)
        # This business's own wrap-up turns it on: tests/test_this_business.py.
        digest = schedules.parse("after-call", "---\nname: After call\nwhen: daily 07:00\ntools: [github-read]\n" + ENDED + "---\nWhat the call changed, for the team.\n")
        self.assertEqual(digest.on, {"call_ended": {"grace": 60}}, "a digest may start after a call too")


class Ended(unittest.TestCase):
    since = NOW - timedelta(days=1)

    def found(self, *events, now=NOW, grace=60):
        return schedevents.call_ended({"grace": grace}, {"events": list(events)}, now, self.since)

    def test_an_ended_call_is_one_event_keyed_by_the_event_and_its_start(self):
        (one,) = self.found(event("evtfounders01", ended=90))
        self.assertEqual(one["kind"], "call_ended")
        self.assertRegex(one["key"], r"\Acall_ended/evtfounders01@[0-9]{8}T[0-9]{4}Z\Z")
        self.assertRegex(one["key"], schedevents._KEY.pattern)
        self.assertEqual(schedevents.call_ref(one["ref"])[0], "evtfounders01")
        self.assertEqual(self.found(event("evtfounders01", ended=200))[0]["key"], self.found(event("evtfounders01", ended=200), now=NOW + timedelta(hours=3))[0]["key"],
                         "the same call, the same key, whenever the tick sees it")

    def test_a_call_still_on_does_not_count(self):
        self.assertEqual(self.found(event(ended=-10)), [], "its end is ahead")

    def test_the_grace_is_respected(self):
        self.assertEqual(self.found(event(ended=59)), [], "Meet has not had its hour")
        self.assertEqual(len(self.found(event(ended=60))), 1)
        self.assertEqual(self.found(event(ended=20), grace=30), [])
        self.assertEqual(len(self.found(event(ended=31), grace=30)), 1)

    def test_only_a_meet_call_the_seat_is_on_or_the_founders_own(self):
        self.assertEqual(self.found(event(kind="event")), [], "no Meet link: not a call")
        self.assertEqual(self.found(event(seat=False, founders=False)), [], "not one of ours")
        self.assertEqual(len(self.found(event(seat=True, founders=False))), 1, "the seat's")
        self.assertEqual(self.found(dict(event(), end=None), dict(event(ident="evtallday001"), start="2026-11-27", end="2026-11-28")), [],
                         "no end, or all day")

    def test_a_call_that_ended_before_the_job_saw_its_trigger_does_not_count(self):
        self.assertEqual(schedevents.call_ended({"grace": 60}, {"events": [event(ended=120)]}, NOW, NOW - timedelta(minutes=30)), [])

    def test_the_run_reads_its_calls_reference(self):
        (one,) = self.found(event())
        self.assertEqual(schedevents.unpack(schedevents.pack([one])), [{"kind": "call_ended", "ref": one["ref"]}],
                         "a call's reference keeps its HH:MM (until 2026-12-11 the colon was refused)")


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = fx.FakeGitHub()

    def test_an_ended_call_starts_one_run(self):
        ledger(self.gh)
        (action,), report = started(self.gh, [event("evtfounders01", ended=90)])
        self.assertEqual(action["id"], "call-wrapup")
        (sent,) = json.loads(action["events"])
        self.assertEqual(sent["kind"], "call_ended")
        self.assertTrue(sent["ref"].startswith("evtfounders01@"))
        (key,) = action["event_entry"]["keys"]
        self.assertTrue(key.startswith("call_ended/evtfounders01@"), key)
        self.assertIn("a call ended", report["events"])

    def test_the_same_call_never_starts_twice(self):
        (key,) = [e["key"] for e in schedevents.call_ended({"grace": 60}, {"events": [event(ended=90)]}, NOW, NOW - timedelta(days=1))]
        ledger(self.gh, {"keys": [key], "started": True, "at": markers.iso(NOW - timedelta(minutes=20)), "refs": ["x"]})
        self.assertEqual(started(self.gh, [event(ended=90)])[0], [], "its key is in the Schedule events ledger")
        self.assertEqual(started(self.gh, [event(ended=90)], now=NOW + timedelta(hours=5))[0], [], "nor hours later")

    def test_a_call_in_progress_or_within_the_grace_starts_nothing(self):
        ledger(self.gh)
        self.assertEqual(started(self.gh, [event(ended=-15)])[0], [])
        self.assertEqual(started(self.gh, [event(ended=30)])[0], [])
        self.assertEqual(len(started(self.gh, [event(ended=30)], now=NOW + timedelta(minutes=31))[0]), 1, "once the grace has passed")

    def test_a_call_with_no_meet_link_starts_nothing(self):
        ledger(self.gh)
        self.assertEqual(started(self.gh, [event(kind="event")])[0], [])

    def test_the_caps_hold(self):
        recent = [{"keys": [f"call_ended/evtearlier{n:02d}@20261127T1{n}00Z"], "started": True, "at": markers.iso(NOW - timedelta(minutes=10 + n)),
                   "refs": ["x"]} for n in range(3)]
        ledger(self.gh, *recent)
        actions, report = started(self.gh, [event(ended=90)])
        self.assertEqual(actions, [], "three starts this hour already (max_per_hour: 3)")
        self.assertIn("1 event(s) waiting", report["events_note"])

    def test_the_first_sight_is_a_baseline_not_a_start(self):
        plan = planner.build_plan(fx.cfg(), self.gh, NOW, 2, [job()], events={"schema": 1, "calls": {"events": [event(ended=90)]}})
        self.assertEqual([a for a in plan["actions"] if a["type"] == "schedule" and not a.get("late")], [])
        (line,) = [a for a in plan["actions"] if a["type"] == "schedule_event_line"]
        self.assertTrue(line["entry"]["keys"][0].startswith("baseline/"))


class TooEarly(unittest.TestCase):
    """A run that starts before Meet has written the call up never marks it
    wrapped up, and a part Meet writes later still makes it due."""

    CALL = {"record": "rec-x1", "date": "2026-11-27", "started_at": "2026-11-27T10:00:00-08:00", "ended_at": "2026-11-27T11:00:00-08:00",
            "notes": "none", "transcript": "none", "participants": 2}

    def test_a_call_just_ended_is_not_read_from_another_record_yet(self):
        empty = meetingread.ledger_of("")
        ended = meetingread._moment(self.CALL["ended_at"])
        self.assertEqual(meetingread.elsewhere([self.CALL], empty, ended + timedelta(minutes=20)), [], "Meet may still write it up")
        self.assertEqual([d for d, _c in meetingread.elsewhere([self.CALL], empty, ended + timedelta(minutes=61))], ["2026-11-27"])

    def test_a_transcript_written_later_makes_it_due(self):
        early = meetingread.ledger_of("rec-x1+")
        self.assertTrue(meetingread.wrapped(self.CALL, early))
        later = dict(self.CALL, transcript="ready")
        self.assertFalse(meetingread.wrapped(later, early))
        self.assertEqual([d for d, _c in meetingread.due([later], early)], ["2026-11-27"])


class Fetch(unittest.TestCase):
    def fetch(self, replies, jobs):
        import tickets_tick
        asked = []

        def call(broker, path, body, most):
            asked.append(json.loads(body))
            return replies.pop(0)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_choice_broker", lambda: "http://broker:8080"), \
             mock.patch.object(schedules, "load_all", lambda folder: jobs):
            tickets_tick.fetch_events(directory)
            with open(os.path.join(directory, tickets_tick.EVENTS_FILE)) as handle:
                return json.load(handle), asked

    def test_the_tick_reads_yesterday_too_and_keeps_each_calls_end(self):
        called = dict(event(), title="Founders call", calendar="main", account="nick", organizer=True)
        data, asked = self.fetch([(200, {"schema": 1, "events": [], "calls": [called]})], [job()])
        self.assertEqual(asked, [{"schema": 1, "days": 2, "calls": True, "back": 1}])
        self.assertEqual(data["calls"]["events"], [{k: event()[k] for k in ("id", "start", "end", "kind", "seat", "founders")}], "never a title")

    def test_an_older_broker_is_asked_again_without_back(self):
        data, asked = self.fetch([(400, {}), (200, {"schema": 1, "events": [], "calls": [event()]})], [job()])
        self.assertEqual(asked, [{"schema": 1, "days": 2, "calls": True, "back": 1}, {"schema": 1, "days": 2, "calls": True}])
        self.assertEqual(len(schedevents.call_ended({"grace": 60}, data["calls"], NOW, NOW - timedelta(days=1))), 1)


if __name__ == "__main__":
    unittest.main()
