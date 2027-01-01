"""Before each call: the agenda and the "Since last call" pages (ticket 543;
docs/meetings.md, "Before the call"; docs/schedules.md, "Before a call").

- `on: call`, the one hook for work that must be ready before a call: a
  Meet event the seat is on, or the founders' own call, starts the job once
  per refresh slot from `before` minutes ahead until the call starts.
- The tick's fetch step reads the shareable calendars for it: ids, times and
  flags only.
- What merged since the last call, by feature, with its previews, built by
  code from the run's snapshot (agentlib/sincecall.py), and the page parts
  it fills, which the store takes.
- The two pages' files, and the jobs that keep them.

Fixtures only: made-up events, repositories and pull requests.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import markers, pagefile, planner, schedevents, schedules, sincecall

import test_pagefile as tp
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB = ("---\nname: Call prep\nwhen: monthly 1 05:00\ntools: [github-read]\n{extra}---\nThe agenda for the call.\n")
CALL = "on:\n  call:\n    before: 60\n    every: 20\nmax_per_hour: 3\n"


def job(extra=CALL):
    return schedules.parse("call-prep", JOB.format(extra=extra))


def event(ident="evtfounders01", minutes=45, seat=True, founders=False, kind="call", start=None):
    at = start or markers.iso(NOW + timedelta(minutes=minutes))
    return {"id": ident, "start": at, "kind": kind, "seat": seat, "founders": founders}


class Trigger(unittest.TestCase):
    def test_a_call_trigger_is_strict(self):
        self.assertEqual(job().on, {"call": {"before": 60, "every": 20}})
        self.assertEqual(job("on:\n  call:\n    before: 30\n").on, {"call": {"before": 30, "every": 20}}, "every 20 minutes by default")
        for bad in ("on:\n  call:\n    before: 5\n", "on:\n  call:\n    before: 600\n", "on:\n  call:\n    every: 90\n",
                    "on:\n  call:\n    before: 15\n    every: 30\n", "on:\n  call:\n    calendar: founders\n", "on:\n  call:\n    before: true\n"):
            with self.subTest(bad=bad), self.assertRaises(schedules.ScheduleError):
                job(bad)
        self.assertIn("a call within 60 minutes", schedevents.words(job().on, 3, 12))

    def test_a_call_the_seat_is_on_or_the_founders_own_starts_it_once_a_slot_until_it_starts(self):
        spec = job().on["call"]
        calendar = {"events": [event("evtseat00001", 45), event("evtfounders1", 10, seat=False, founders=True),
                               event("evtnotours01", 30, seat=False), event("evtlater0001", 90), event("evtstarted01", -5),
                               event("evtnotcall01", 30, kind="event"), {"id": "evtallday001", "start": "2026-12-09", "kind": "call", "seat": True}]}
        found = schedevents.call(spec, calendar, NOW)
        self.assertEqual(sorted(e["ref"].split("@")[0] for e in found), ["evtfounders1", "evtseat00001"],
                         "not one the seat is not on, one too far ahead, one already started, a plain event or an all-day one")
        seat = next(e for e in found if e["ref"].startswith("evtseat00001"))
        self.assertTrue(seat["key"].startswith("call/evtseat00001/") and seat["key"].endswith("/r0"), seat["key"])
        self.assertRegex(seat["key"], schedevents._KEY.pattern)
        self.assertEqual(schedevents.call_ref(seat["ref"])[0], "evtseat00001")
        founders = next(e for e in found if e["ref"].startswith("evtfounders1"))
        self.assertTrue(founders["key"].endswith("/r2"), "ten minutes before: the third refresh")
        # The same call twenty minutes on is the next slot: a new key, a new start.
        later = schedevents.call(spec, {"events": [event("evtseat00001", start=seat["ref"].split("@")[1].replace("Z", ":00Z"))]},
                                 NOW + timedelta(minutes=20))
        self.assertEqual([e["key"][-3:] for e in later], ["/r1"])
        self.assertEqual(json.loads(schedevents.pack(found))[0].keys(), {"kind", "ref"}, "the run gets the reference only, never a title")

    def test_the_planner_starts_the_job_from_the_calendar_the_tick_read(self):
        gh = fx.FakeGitHub()
        base = {"keys": [f"baseline/{schedevents.digest(job().on)}"], "started": False, "at": markers.iso(NOW - timedelta(hours=5))}
        comments = [fx.comment(schedevents.line("call-prep", 4000, dict(base, nonce="0" * 16)), user=fx.ACTIONS_BOT)]
        gh.state_issue(schedevents.TITLE, 91, comments)
        plan = planner.build_plan(fx.cfg(), gh, NOW, 2, [job()], events={"schema": 1, "calls": {"events": [event("evtseat00001", 45)]}})
        (start,) = [a for a in plan["actions"] if a["type"] == "schedule" and not a.get("late")]
        (sent,) = json.loads(start["events"])
        self.assertEqual(sent["kind"], "call")
        self.assertTrue(sent["ref"].startswith("evtseat00001@"))
        self.assertTrue(start["event_entry"]["keys"][0].startswith("call/evtseat00001/"))


class Fetch(unittest.TestCase):
    def test_the_tick_reads_the_calendar_for_a_call_job_and_keeps_ids_times_and_flags(self):
        import tickets_tick
        asked = []

        def call(broker, path, body, most):
            asked.append((path, json.loads(body)))
            return 200, {"schema": 1, "events": [dict(event("evtseat00001", 45), title="Founders call", end="x", outside=False),
                                                 {"id": "evtlunch0001", "start": "x", "kind": "event", "title": "Lunch"}]}
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_choice_broker", lambda: "http://broker:8080"), \
             mock.patch.object(schedules, "load_all", lambda folder: [job()]):
            said = tickets_tick.fetch_events(directory)
            with open(os.path.join(directory, tickets_tick.EVENTS_FILE)) as handle:
                data = json.load(handle)
        self.assertEqual(asked, [("/v1/google/calendar", {"schema": 1, "days": 2, "calls": True})])
        self.assertEqual(data["calls"]["events"], [{"id": "evtseat00001", "start": event()["start"], "kind": "call", "seat": True, "founders": False}],
                         "calls only, and never a title")
        self.assertIn("1 call(s)", said)

    def fetch(self, replies):
        import tickets_tick
        asked = []

        def call(broker, path, body, most):
            asked.append(json.loads(body))
            return replies.pop(0)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_choice_broker", lambda: "http://broker:8080"), \
             mock.patch.object(schedules, "load_all", lambda folder: [job()]):
            tickets_tick.fetch_events(directory)
            with open(os.path.join(directory, tickets_tick.EVENTS_FILE)) as handle:
                return json.load(handle), asked

    def test_the_founders_call_on_a_calendar_that_is_not_shareable_starts_the_job(self):
        """The broker's `calls`: the founders' own call found by its Meet code
        through the connection that organises it. The shareable calendars hold
        nothing of it; the job still starts, and nothing but ids, times and
        flags is kept."""
        organised = dict(event("evtnickcall1", 45, seat=False, founders=True), end="x", calendar="main", account="nick", organizer=True)
        data, asked = self.fetch([(200, {"schema": 1, "events": [{"id": "evtlunch0001", "start": "x", "kind": "event", "title": "Lunch"}],
                                         "calls": [organised]})])
        self.assertEqual(asked, [{"schema": 1, "days": 2, "calls": True}])
        self.assertEqual(data["calls"]["events"], [{"id": "evtnickcall1", "start": organised["start"], "kind": "call", "seat": False, "founders": True}])
        self.assertNotIn("evtlunch0001", json.dumps(data), "an event that is not a call is never kept")
        self.assertNotIn("Lunch", json.dumps(data))
        started = schedevents.call({"before": 60, "every": 20}, data["calls"], NOW)
        self.assertEqual([e["ref"].split("@")[0] for e in started], ["evtnickcall1"])
        # Seen on a shareable calendar too: once.
        data, _ = self.fetch([(200, {"schema": 1, "events": [event("evtnickcall1", 45, seat=True)], "calls": [organised]})])
        self.assertEqual(data["calls"]["events"], [{"id": "evtnickcall1", "start": organised["start"], "kind": "call", "seat": True, "founders": True}])

    def test_an_older_broker_is_asked_again_without_calls(self):
        data, asked = self.fetch([(400, {"error": "bad request"}), (200, {"schema": 1, "events": [event("evtseat00001", 45)]})])
        self.assertEqual(asked, [{"schema": 1, "days": 2, "calls": True}, {"schema": 1, "days": 2}])
        self.assertEqual([e["id"] for e in data["calls"]["events"]], ["evtseat00001"])


def snapshot(*pulls) -> dict:
    return {"closed_in_last_14_days": list(pulls)}


def pull(number, title, merged_at, previews=None):
    item = {"number": number, "title": title, "url": f"https://github.com/acme/app/pull/{number}", "closed_at": merged_at, "merged_at": merged_at}
    if previews:
        item["previews"] = previews
    return item


SHOT = "https://github.com/user-attachments/assets/0b1e3c55-1c3e-4c1d-9c55-0f0e0d0c0b0a"


class Shipped(unittest.TestCase):
    def test_previews_are_githubs_own_pictures(self):
        body = (f"Before and after:\n![after]({SHOT})\n<img width=\"400\" src=\"https://private-user-images.githubusercontent.com/1/2.png?jwt=x\">\n"
                "![tracker](https://evil.example/x.png) and a [link](https://github.com/acme/app/pull/1)")
        self.assertEqual(sincecall.previews_of(body), [SHOT, "https://private-user-images.githubusercontent.com/1/2.png?jwt=x"])

    def test_a_repository_that_could_not_be_read_is_named(self):
        now = datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc)
        silent = {**snapshot(), "could_not_fetch": ["_closed: 0 this job has no pass for it"]}
        for repos, start in (({"engine": silent}, "Nothing merged since the call of 2026-12-06 in what could be read."),
                             ({"engine": silent, "app": snapshot(pull(12, "Fix a typo", "2026-12-06T18:00:00Z"))}, "1 pull request(s) merged")):
            data = sincecall.collect(repos, {"call": {"date": "2026-12-06"}}, None, now)
            text = sincecall._features_text(data)
            self.assertTrue(text.startswith(start), text)
            self.assertIn("Not known: what merged in engine, which could not be read.", text)

    def test_merged_since_the_last_call_by_feature(self):
        now = datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc)
        repos = {"app": snapshot(pull(10, "VECTOR joins calls by itself", "2026-12-08T18:00:00Z", [SHOT]),
                                 pull(11, "Calendar sheet design", "2026-12-07T18:00:00Z"),
                                 pull(12, "Fix a typo", "2026-12-06T18:00:00Z"),
                                 pull(9, "Older work", "2026-12-01T18:00:00Z"),
                                 {"number": 13, "title": "Closed, not merged", "closed_at": "2026-12-08T10:00:00Z", "merged_at": None})}
        data = sincecall.collect(repos, {"call": {"date": "2026-12-06"}}, None, now)
        self.assertEqual((data["since"], data["since_why"]), ("2026-12-06", "since the call of 2026-12-06"))
        self.assertEqual([m["number"] for m in data["merged"]], [10, 11, 12], "since the call's day, newest first; never one closed unmerged")
        self.assertEqual([(f["feature"], f["pulls"]) for f in data["features"]], [("ticket 1848", ["app#10", "app#11"]), ("app", ["app#12"])])
        fallback = sincecall.collect(repos, {"call": None}, None, now)
        self.assertEqual(fallback["since"], "2026-12-01")
        self.assertIn("7 days", fallback["since_why"])
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, sincecall.FILE), "w") as handle:
                json.dump(data, handle)
            filled = sincecall.fills(directory)
        merged = pagefile.filled_options("timeline", filled["since_call.merged"])["moments"]
        self.assertEqual(merged[0]["link"], "https://github.com/acme/app/pull/10")
        self.assertIn("ticket 1848", merged[0]["detail"])
        previews = pagefile.filled_options("timeline", filled["since_call.previews"])["moments"]
        self.assertEqual([p["link"] for p in previews], [SHOT], "the picture's own address, kept whole")
        text = pagefile.filled_options("note", filled["since_call.features"])["text"]
        self.assertIn("### ticket 1848", text)
        self.assertIn("app#11 Calendar sheet design", text)
        # Since the call's day in the business's zone, by time: 03:00 UTC on the 6th is the 5th in Los Angeles.
        from zoneinfo import ZoneInfo
        late = sincecall.collect({"app": snapshot(pull(14, "The evening before", "2026-12-06T03:00:00Z"), pull(15, "The call's morning", "2026-12-06T16:00:00Z"))},
                                 {"call": {"date": "2026-12-06"}}, None, now.astimezone(ZoneInfo("America/Los_Angeles")))
        self.assertEqual([m["number"] for m in late["merged"]], [15])
        self.assertEqual(late["since_at"], "2026-12-06T08:00:00Z")
        empty = pagefile.filled_options("timeline", {"moments": [], "today": "2026-12-08"})
        self.assertEqual(empty["moments"], [{"at": "2026-12-08", "title": pagefile.UNFILLED}])


class Pages(unittest.TestCase):
    # The engine's templates (every copy has them); this business's own files are the same bytes where it keeps them.
    TEMPLATES = os.path.join(ROOT, "templates")

    def test_the_business_files_are_the_templates(self):
        for path in ("schedules/call-prep.md", "schedules/call-demo.md", "pages/call-prep.json", "pages/call-demo.json"):
            mine = os.path.join(ROOT, path)
            if not os.path.exists(mine):
                continue
            with self.subTest(path=path), open(mine, encoding="utf-8") as a, open(os.path.join(self.TEMPLATES, path), encoding="utf-8") as b:
                self.assertEqual(a.read(), b.read())

    def test_both_jobs_start_before_a_call_and_keep_their_pages(self):
        found = {s.id: s for s in schedules.load_all(os.path.join(self.TEMPLATES, "schedules"))}
        for name in ("call-prep", "call-demo"):
            with self.subTest(job=name):
                self.assertIn("call", found[name].on)
                self.assertTrue(found[name].page)
                self.assertEqual(found[name].carry_forward, "call-wrapup", "since the last call, from the wrap-up")
        self.assertIn("agents:schedules/founders-brief.md", found["call-prep"].read_files, "the founders brief's own rules, read, not copied")
        demo, prep = pagefile.load(self.TEMPLATES, "call-demo"), pagefile.load(self.TEMPLATES, "call-prep")
        self.assertEqual((demo["order"], prep["order"]), (1, 2), "the demo first on the shelf, then the agenda")
        self.assertEqual(pagefile.fills(demo), ["since_call.features", "since_call.merged", "since_call.previews"])

    def test_the_demo_page_with_its_parts_filled_is_a_save_the_store_takes(self):
        now = datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc)
        data = sincecall.collect({"app": snapshot(pull(10, "VECTOR joins calls by itself", "2026-12-08T18:00:00Z", [SHOT]))},
                                 {"call": {"date": "2026-12-06"}}, None, now)
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, sincecall.FILE), "w") as handle:
                json.dump(data, handle)
            filled = sincecall.fills(directory)
        body = pagefile.save_body(pagefile.load(self.TEMPLATES, "call-demo"), "call-demo", "Meetings moved most.", "call-demo-1-1", "this run", filled=filled)
        tp.store_pages().check_declaration(body, tp.store_screen().Screen(tp.STORE_KEEPS))

    def test_a_title_the_store_screens_longer_is_still_taken(self):
        """ticket 2594: every run of the demo page was refused with
        `widget_merged_moment_title_too_long`. The title was cut to the
        store's limit, and the store's screen then put "[name taken out]"
        in place of a name, longer than the name."""
        store = tp.store_pages()
        self.assertEqual((pagefile.MAX_MOMENTS, pagefile.MAX_MOMENT_TITLE, pagefile.MAX_MOMENT_DETAIL),
                         (store.MAX_MOMENTS, store.MAX_MOMENT_TITLE, store.MAX_MOMENT_DETAIL), "the store's own limits")
        self.assertEqual(pagefile.MAX_NOTE, store.MAX_NOTE)
        now = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
        title = "Onboarding: " + "the studio flow keeps its place " * 2 + "as Sarah Lopez and Mark Rivera asked"
        data = sincecall.collect({"app": snapshot(pull(10, title, "2026-12-11T18:00:00Z", [SHOT]))}, {"call": {"date": "2026-12-10"}}, None, now)
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, sincecall.FILE), "w") as handle:
                json.dump(data, handle)
            filled = sincecall.fills(directory)
        moments = pagefile.filled_options("timeline", filled["since_call.merged"])["moments"]
        self.assertLessEqual(len(moments[0]["title"]), store.MAX_MOMENT_TITLE)
        body = pagefile.save_body(pagefile.load(self.TEMPLATES, "call-demo"), "call-demo", "Onboarding moved.", "call-demo-1-1", "this run", filled=filled)
        screen = tp.store_screen().Screen(tp.STORE_KEEPS)
        kept = store.check_declaration(body, screen)
        (merged,) = [w for w in kept["widgets"] if w["id"] == "merged"]
        self.assertLessEqual(len(merged["options"]["moments"][0]["title"]), store.MAX_MOMENT_TITLE)
        self.assertIn("[name taken out]", merged["options"]["moments"][0]["title"])
        # A writer over the limit is still refused: only the store's own markers are cut.
        with self.assertRaises(store.Invalid):
            store.check_declaration(dict(body, widgets=[dict(merged, options={"moments": [{"at": "2026-12-11", "title": "x" * 121}]})]), screen)


if __name__ == "__main__":
    unittest.main()


class Notes(unittest.TestCase):
    """The job's own block on the call's event, through the run's grant (docs/google.md, "Notes on a call's event")."""

    def run_notes(self, job_id, answer, events, replies, shipped=None, older=False):
        import ghosts_mcp
        import schedule as sched
        sent = []

        def call(grant, method, path, body, **_):
            sent.append(body)
            if body.get("op") == "calendar" and older and body["args"].get("calls"):
                return 422, {"error": "refused", "why": "calls: not an argument"}
            return replies.pop(0) if body.get("op") != "calendar" else (200, {"schema": 1, "op": "calendar", "events": events})
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, schedevents.FILE), "w") as handle:
                json.dump({"schema": 1, "events": [{"kind": "call", "ref": "evtseat00001@2026-12-09T17:00Z"}, {"kind": "merged", "ref": "app#1"}]}, handle)
            if shipped:
                with open(os.path.join(directory, sincecall.FILE), "w") as handle:
                    json.dump(shipped, handle)
            # The page as the run wrote it (`write_page`): its title and fills from the engine's page file.
            page = pagefile.load(os.path.join(ROOT, "templates"), job_id)
            with mock.patch.object(ghosts_mcp, "with_retries", call):
                done = sched.call_notes(schedules.parse(job_id, JOB.format(extra=CALL)), answer, {"grant": "g"},
                                        {"written": True, "page_id": "pg_" + "b" * 26, "title": page["title"], "fills": pagefile.fills(page)}, directory)
        return done, sent

    def test_the_agenda_goes_on_the_organisers_event_else_the_seats(self):
        answer = "Digest.\n\n## For the page\n1. Pricing decision\n2. Hiring\n"
        events = [{"id": "evtseat00001", "calendar": "main", "account": "seat"}, {"id": "evtseat00001", "calendar": "founders", "account": "default"},
                  {"id": "evtother0001", "calendar": "main", "account": "default"}]
        done, sent = self.run_notes("call-prep", answer, events, [(403, {"error": "refused", "reason": "forbidden"}), (200, {"result": {"block": "written"}})])
        self.assertTrue(done["written"], done)
        acts = [b for b in sent if b.get("op") == "event_update"]
        self.assertEqual([a["args"].get("account") for a in acts], [None, "seat"], "the organiser's connection first, then the seat's")
        self.assertEqual(acts[0]["args"]["calendar"], "founders")
        self.assertEqual(acts[0]["args"]["block_name"], "call-prep")
        title = pagefile.load(os.path.join(ROOT, "templates"), "call-prep")["title"]
        self.assertTrue(acts[0]["args"]["block"].startswith(title + ": {{page:pg_" + "b" * 26 + "}}"), "the page's own title")
        self.assertNotEqual(title, "Agenda and brief", "never the one fixed label")
        self.assertIn("1. Pricing decision", acts[0]["args"]["block"])
        self.assertEqual(set(acts[0]["args"]), {"calendar", "event_id", "block_name", "block"}, "never a description, a guest or a mail")
        self.assertEqual(done["links"], [{"meeting": "calendar/evtseat00001@2026-12-09T17:00Z", "page": "pg_" + "b" * 26, "role": "agenda",
                                          "tickets": ["ticket 12"]}], "the keyed link of the meeting, its page and its tickets")

    def test_the_notes_go_on_the_organisers_own_event_through_its_connection(self):
        """Only the calls are read (`calls`), and a guest's copy is never
        written when the organiser's own is there."""
        events = [{"id": "evtseat00001", "calendar": "calls", "account": "default", "organizer": False},
                  {"id": "evtseat00001", "calendar": "calls", "account": "nick", "organizer": True}]
        done, sent = self.run_notes("call-prep", "## For the page\n1. Pricing\n", events, [(200, {"result": {"block": "written"}})])
        self.assertTrue(done["written"], done)
        self.assertEqual([b for b in sent if b.get("op") == "calendar"], [{"op": "calendar", "args": {"days": 2, "calls": True}}])
        (act,) = [b for b in sent if b.get("op") == "event_update"]
        self.assertEqual((act["args"]["account"], act["args"]["calendar"]), ("nick", "calls"))
        # The organiser's copy refused: never the guest's instead.
        done, sent = self.run_notes("call-prep", "## For the page\n1. Pricing\n", events, [(422, {"error": "refused", "why": "changed_meanwhile"})])
        self.assertFalse(done["written"])
        self.assertEqual([a["args"].get("account") for a in sent if a.get("op") == "event_update"], ["nick"])

    def test_an_older_broker_is_read_as_before(self):
        done, sent = self.run_notes("call-prep", "## For the page\n1. Pricing\n", [{"id": "evtseat00001", "calendar": "founders", "account": "default"}],
                                    [(200, {"result": {"block": "written"}})], older=True)
        self.assertTrue(done["written"], done)
        self.assertEqual([b["args"] for b in sent if b.get("op") == "calendar"], [{"days": 2, "calls": True}, {"days": 2}])

    def test_the_demo_block_says_what_merged_and_nothing_without_a_call(self):
        shipped = {"schema": 1, "since_why": "since the call of 2026-12-06", "merged": [{"number": 1}, {"number": 2}],
                   "features": [{"feature": "ticket 1848", "pulls": ["app#1", "app#2"]}]}
        done, sent = self.run_notes("call-demo", "## For the page\nMeetings moved.", [{"id": "evtseat00001", "calendar": "founders", "account": "default"}],
                                    [(200, {"result": {"block": "written"}})], shipped)
        (act,) = [b for b in sent if b.get("op") == "event_update"]
        self.assertTrue(act["args"]["block"].startswith(pagefile.load(os.path.join(ROOT, "templates"), "call-demo")["title"] + ": {{page:pg_" + "b" * 26 + "}}"),
                        "the page's own title")
        self.assertIn("2 pull request(s) merged since the call of 2026-12-06, in 1 feature(s).", act["args"]["block"])
        self.assertIn("- ticket 1848: 2", act["args"]["block"])
        # The agenda job reads `_shipped.json` too (ticket 2594): its block is still its agenda, under its own page's title.
        done, sent = self.run_notes("call-prep", "## For the page\n1. Pricing decision\n", [{"id": "evtseat00001", "calendar": "founders", "account": "default"}],
                                    [(200, {"result": {"block": "written"}})], shipped)
        (act,) = [b for b in sent if b.get("op") == "event_update"]
        self.assertEqual(act["args"]["block"], pagefile.load(os.path.join(ROOT, "templates"), "call-prep")["title"] + ": {{page:pg_" + "b" * 26 + "}}\n1. Pricing decision")
        import schedule as sched
        with tempfile.TemporaryDirectory() as directory:
            nothing = sched.call_notes(schedules.parse("call-prep", JOB.format(extra=CALL)), "", {"grant": "g"}, {"written": True, "page_id": "pg_x"}, directory)
        self.assertFalse(nothing["written"])
