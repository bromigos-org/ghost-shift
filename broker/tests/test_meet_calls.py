"""Every call, within minutes (docs/google.md, "Every call, once" and "Within
minutes of a call"): Meet's list asked only in its documented filter
grammar and Google's refusal said in its own words; each call of a date
read whole, oldest first, with the Docs its calendar event attaches and its
notes link to, customers' files and calendars kept out; a range of calls
listed for a backfill; the Workspace Events subscription made and renewed
on the account's own Meet scope; Meet's events written on the bus and the
call handed to the tick once, with the calendar-gated check as the safety
net; a Claude Team export matched to the call, secrets masked. Against
synthetic stand-ins for Google and Pub/Sub; never the real ones.

    python3 -m unittest discover -s broker/tests -v
"""

from __future__ import annotations

import base64
import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import claudeexport  # noqa: E402
import google_desk as gd  # noqa: E402
import meetcalls  # noqa: E402
import pubsub  # noqa: E402
import relay  # noqa: E402
from test_alerts import Broker as AlertsBroker, PubSub, registry  # noqa: E402
from test_google import (CONFIG, CUSTOMER_DOC, CUSTOMER_WORDS, DOC, NOTES, NOTES_DOC, PDF, SECRET_WORDS, SHEET, TRANSCRIPT_DOC, FakeGoogle,  # noqa: E402
                         desk, write_credentials)

# 2026-11-29 in Los Angeles: a morning call at 09:00 (17:00 UTC) and the evening call at 18:00 (02:00 UTC on the 30th).
MORNING_NOTES = "doc-morning-001"
TOPIC = "projects/acme-prod/topics/acme-meet-events"
SUBSCRIPTION = "projects/acme-prod/subscriptions/acme-meet-events-lab"
MEET_SOURCE = {"name": "meet", "kind": "meet", "arrives": "held", "subscription": SUBSCRIPTION, "topic": TOPIC, "mailbox": "default",
               "rules": [{"when": {"type": ["call.ended", "call.notes_ready", "call.transcript_ready"]}, "then": ["tick"]}]}


class MeetGoogle(FakeGoogle):
    """Google with two calls on the 29th, a calendar event that attaches
    files, Meet's spaces and the Workspace Events API."""

    def __init__(self):
        super().__init__()
        self.files[MORNING_NOTES] = {"name": "Standup - Notes by Gemini", "mimeType": gd.GOOGLE_DOC, "parents": [NOTES], "size": "100",
                                     "text": "Morning notes.\nThe plan: https://docs.google.com/spreadsheets/d/" + SHEET + "/edit\n"}
        self.records = [{"name": "conferenceRecords/rec-29", "startTime": "2026-11-30T02:00:00.123456Z", "endTime": "2026-11-30T03:00:00Z",
                         "space": "spaces/space-founders"},
                        {"name": "conferenceRecords/rec-29a", "startTime": "2026-11-29T17:00:00Z", "endTime": "2026-11-29T17:20:00Z",
                         "space": "spaces/space-standup", "code": "std-updt-now"},
                        {"name": "conferenceRecords/rec-live", "startTime": "2026-11-30T05:00:00Z", "space": "spaces/space-founders"},
                        {"name": "conferenceRecords/rec-22", "startTime": "2026-11-23T02:00:00Z", "endTime": "2026-11-23T03:00:00Z"}]
        self.artifacts["rec-29a"] = {"smartNotes": [{"state": "FILE_GENERATED", "docsDestination": {"document": MORNING_NOTES}}], "transcripts": []}
        self.artifacts["rec-live"] = {"smartNotes": [{"state": "STARTED"}], "transcripts": []}
        self.spaces = {"space-founders": "abc-mnop-xyz", "space-standup": "std-updt-now"}
        founders = self.events["primary"][0]
        founders.update(start={"dateTime": "2026-11-29T18:00:00-08:00"}, end={"dateTime": "2026-11-29T19:00:00-08:00"},
                        attachments=[{"fileId": DOC, "title": "Plan"}, {"fileId": CUSTOMER_DOC, "title": "contract"}, {"fileId": PDF, "title": "Deck"}])
        self.files[NOTES_DOC]["text"] += "Linked: https://docs.google.com/document/d/" + DOC + "/edit and https://docs.google.com/document/d/" + CUSTOMER_DOC + "\n"
        self.subscriptions, self.workspace_calls = {}, []
        self.records_fail = None

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if parts.netloc == "workspaceevents.googleapis.com":
            self.calls.append((method, url, dict(headers), body))
            self.workspace_calls.append((method, parts.path, json.loads(body) if body else None, dict(urllib.parse.parse_qsl(parts.query))))
            if method == "POST" and parts.path == "/v1/subscriptions":
                made = json.loads(body)
                if any(s["targetResource"] == made["targetResource"] for s in self.subscriptions.values()):
                    return 409, {}, b'{"error": {"code": 409, "status": "ALREADY_EXISTS"}}'
                name = f"subscriptions/sub-{len(self.subscriptions) + 1}"
                self.subscriptions[name] = dict(made, name=name, state="ACTIVE")
                return self.ok({"name": "operations/op-1", "done": True, "response": self.subscriptions[name]})
            if method == "GET" and parts.path == "/v1/subscriptions":
                return self.ok({"subscriptions": list(self.subscriptions.values())})
            name = parts.path[len("/v1/"):].split(":")[0]
            if name not in self.subscriptions:
                return 404, {}, b'{"error": {"code": 404}}'
            if method == "GET":
                return self.ok(self.subscriptions[name])
            if method == "PATCH":
                return self.ok({"name": "operations/op-2", "done": True, "response": self.subscriptions[name]})
            if parts.path.endswith(":reactivate"):
                self.subscriptions[name]["state"] = "ACTIVE"
                return self.ok({"name": "operations/op-3", "done": True})
        if url == "https://www.googleapis.com/oauth2/v3/userinfo":
            self.calls.append((method, url, dict(headers), body))
            return self.ok({"sub": "112233445566778899"})
        if parts.netloc == "meet.googleapis.com" and parts.path == "/v2/conferenceRecords" and self.records_fail:
            self.calls.append((method, url, dict(headers), body))
            return 400, {}, self.records_fail
        return super().__call__(method, url, headers, body, timeout)


def meet_config(**meet):
    config = copy.deepcopy(CONFIG)
    config["businesses"]["example"]["meet"] = {"notes_folder": NOTES, **meet}
    return config


class DeskCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = MeetGoogle()
        self.desk = desk(config=meet_config(), fake=self.fake, directory=self.tmp.name)

    def read(self, what, **args):
        return self.desk.read("example", what, args)


class Filter(DeskCase):
    def test_only_the_documented_grammar_is_sent(self):
        self.read("meeting", date="2026-11-29")
        self.read("calls", since="2026-11-28")
        for sent in self.fake.meet_filters:
            self.assertNotIn("IS NOT NULL", sent)
            self.assertNotIn('start_time<"', sent)
            self.assertNotIn(" OR ", sent)
            self.assertNotIn("(", sent)

    def test_a_call_still_on_is_left_out_by_code(self):
        calls = self.read("calls", since="2026-11-29")["calls"]
        self.assertNotIn("rec-live", [c["record"] for c in calls], "no endTime: the call is still on")

    def test_googles_refusal_is_said_in_its_own_words(self):
        self.fake.records_fail = json.dumps({"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                       "message": "Invalid filter for a@example.com token ya29." + "x" * 60 + " see https://x.example/y"}}).encode()
        with self.assertRaises(gd.GoogleError) as caught:
            self.read("meeting", date="2026-11-29")
        self.assertEqual(caught.exception.reason, "google_refused")
        self.assertTrue(caught.exception.detail.startswith("INVALID_ARGUMENT: Invalid filter"))
        for leak in ("a@example.com", "ya29.", "https://"):
            self.assertNotIn(leak, caught.exception.detail)

    def test_the_fake_refuses_what_google_refuses(self):
        from test_google import meet_filter
        self.assertIsNone(meet_filter('start_time>="2026-11-29T08:00:00.000Z" AND start_time<"2026-11-30T08:00:00.000Z"'))
        self.assertIsNone(meet_filter('start_time>="2026-11-29T08:00:00.000Z" AND end_time IS NOT NULL'))
        self.assertIsNone(meet_filter('(space.meeting_code = "abc-mnop-xyz" OR space.meeting_code = "std-updt-now")'))
        self.assertIsNotNone(meet_filter('space.meeting_code = "abc-mnop-xyz" AND start_time>="2026-11-29T08:00:00.000Z" AND start_time<="2026-11-30T07:59:59.999Z"'))


class EveryCall(DeskCase):
    def test_every_call_of_a_date_oldest_first_each_under_its_own_line(self):
        found = self.read("meeting", date="2026-11-29", every=True)["meeting"]
        self.assertEqual([c["record"] for c in found["calls"]], ["rec-29a", "rec-29"])
        self.assertEqual([c["account"] for c in found["calls"]], ["default", "default"])
        lines = found["text"].split("\n")
        self.assertTrue(lines[0].startswith("# Call: "), lines[0])
        self.assertIn("# Call: Founders call (18:00-19:00)", found["text"], "the calendar event's title, the call's local times")
        self.assertLess(found["text"].index("Morning notes."), found["text"].index("Ship the brief on Monday."))
        self.assertEqual(found["title"], "2 calls")

    def test_an_earlier_calls_lines_keep_their_numbers_when_a_later_call_comes(self):
        evening = self.fake.artifacts["rec-29"]
        self.fake.artifacts["rec-29"] = {"smartNotes": [], "transcripts": []}
        before = self.read("meeting", date="2026-11-29", every=True)["meeting"]["text"].split("\n")
        self.fake.artifacts["rec-29"] = evening
        after = self.read("meeting", date="2026-11-29", every=True)["meeting"]["text"].split("\n")
        self.assertEqual(after[: len(before) - 1], before[:-1], "the morning call's lines are where they were")

    def test_one_call_by_its_record(self):
        found = self.read("meeting", record="rec-29a")["meeting"]
        self.assertEqual((found["record"], found["date"]), ("rec-29a", "2026-11-29"))
        self.assertIsNone(self.read("meeting", record="rec-none")["meeting"])
        with self.assertRaises(gd.Refusal):
            self.read("meeting", record="../etc")
        with self.assertRaises(gd.Refusal):
            self.read("meeting", every=True)

    def test_the_range_of_calls_for_a_backfill(self):
        calls = self.read("calls", since="2026-11-22", until="2026-11-29")["calls"]
        self.assertEqual([(c["record"], c["date"], c["notes"], c["transcript"]) for c in calls],
                         [("rec-22", "2026-11-22", "none", "pending"), ("rec-29a", "2026-11-29", "ready", "none"), ("rec-29", "2026-11-29", "ready", "ready")])
        self.assertNotIn("text", json.dumps(calls), "metadata only")
        with self.assertRaises(gd.Refusal):
            self.read("calls", since="2026-09-01", until="2026-11-29")


class Attached(DeskCase):
    def test_the_events_attachments_and_the_linked_docs_are_read_customers_never(self):
        found = self.read("meeting", record="rec-29")["meeting"]
        self.assertIn("# Attached: Plan", found["text"])
        self.assertIn(SECRET_WORDS, found["text"], "a document's words are data, carried as they are")
        self.assertNotIn(CUSTOMER_WORDS, found["text"])
        self.assertNotIn("Jane Customer contract", json.dumps(found), "a customer file is not even named")
        attached = found["attached"]
        self.assertIn({"file": DOC, "read": True}, attached)
        self.assertIn({"file": None, "read": False, "why": "customer data"}, attached)
        self.assertTrue(any(a["file"] == PDF and not a["read"] for a in attached), "a PDF is not read as text")
        self.assertEqual(found["documents"], [NOTES_DOC, TRANSCRIPT_DOC])
        self.assertEqual(found["outside_attendees"], 1)

    def test_a_link_in_the_notes_is_read(self):
        found = self.read("meeting", record="rec-29a")["meeting"]
        self.assertIn("# Attached: Numbers", found["text"])

    def test_a_call_on_a_customer_calendar_stays_out(self):
        config = meet_config()
        config["businesses"]["example"]["calendars"]["mine"] = "primary"
        config["businesses"]["example"]["customer_data"]["calendars"] = ["sales", "mine"]
        marked = desk(config=config, fake=self.fake, directory=self.tmp.name)
        self.assertIsNone(marked.read("example", "meeting", {"record": "rec-29"})["meeting"])

    def test_secrets_in_an_attachment_are_masked(self):
        self.fake.files[DOC]["text"] = "Plan\napi_key = sk-ant-" + "k" * 40 + "\n"
        found = self.read("meeting", record="rec-29")["meeting"]
        self.assertNotIn("sk-ant-", found["text"])
        self.assertIn("api_key = [masked]", found["text"])


EXPORT = [
    {"uuid": "c1", "name": "Instagram to paid funnel", "created_at": "2026-11-30T02:10:00Z",
     "chat_messages": [{"sender": "assistant", "created_at": "2026-11-30T02:12:00Z",
                        "content": [{"type": "text", "text": "Here is the page."},
                                    {"type": "tool_use", "name": "artifacts", "input": {"id": "funnel", "command": "create", "title": "Funnel map",
                                                                                         "content": "Step 1: reels\nKey: sk-" + "q" * 30}},
                                    {"type": "tool_use", "name": "artifacts", "input": {"id": "funnel", "command": "update", "old_str": "reels",
                                                                                         "new_str": "reels and stories"}}]}]},
    {"uuid": "c2", "name": "Holiday plans", "created_at": "2026-11-20T10:00:00Z",
     "chat_messages": [{"sender": "assistant", "created_at": "2026-11-20T10:01:00Z",
                        "content": [{"type": "tool_use", "name": "artifacts", "input": {"id": "x", "command": "create", "title": "Trip", "content": "Beach"}}]}]},
    {"uuid": "c3", "name": "Founders call follow-up", "created_at": "2026-11-29T20:00:00Z",
     "chat_messages": [{"sender": "assistant", "created_at": "2026-11-29T20:01:00Z",
                        "content": [{"type": "tool_use", "name": "artifacts", "input": {"id": "y", "command": "create", "title": "Agenda",
                                                                                         "content": "password: hunter2\nAgenda"}}]}]},
]


class ClaudeExport(unittest.TestCase):
    START = datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc)
    END = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)

    def test_the_calls_pages_by_time_and_by_title_secrets_masked(self):
        found = dict(claudeexport.for_call(EXPORT, self.START, self.END, "Founders call"))
        self.assertEqual(sorted(found), ["Founders call follow-up / Agenda", "Instagram to paid funnel / Funnel map"])
        self.assertIn("reels and stories", found["Instagram to paid funnel / Funnel map"], "an update is applied")
        self.assertNotIn("sk-qqq", found["Instagram to paid funnel / Funnel map"])
        self.assertEqual(found["Founders call follow-up / Agenda"], "password: [masked]\nAgenda")

    def test_anything_but_an_export_gives_nothing(self):
        self.assertEqual(claudeexport.for_call({"not": "a list"}, self.START, self.END), [])
        self.assertEqual(claudeexport.for_call([1, "x", {"chat_messages": "no"}], self.START, self.END), [])

    def test_the_export_file_itself_is_never_read_with_the_call(self):
        # A Team export holds every member's work: only what a member brought in as their own is read (claudeimport.py).
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write_credentials(tmp.name)
        fake = MeetGoogle()
        fake.files["folder-claude-01"] = {"name": "Claude export", "mimeType": gd.FOLDER, "parents": ["folder-root-0001"]}
        fake.files["file-convs-0001"] = {"name": "conversations.json", "mimeType": "application/json", "parents": ["folder-claude-01"], "size": "900",
                                         "text": json.dumps(EXPORT)}
        found = desk(config=meet_config(claude_export_folder="folder-claude-01"), fake=fake, directory=tmp.name).read(
            "example", "meeting", {"record": "rec-29"})["meeting"]
        self.assertNotIn("# Claude:", found["text"])
        self.assertNotIn("Funnel map", found["text"])


class Wakes:
    def __init__(self):
        self.rung = []

    def ring(self, business, why="plane"):
        self.rung.append((business, why))


class Keeper(DeskCase):
    def setUp(self):
        super().setUp()
        self.now = 1796011200.0      # 2026-11-30 04:00 UTC: the 29th, 20:00 in Los Angeles
        self.wakes = Wakes()
        self.keeper = meetcalls.MeetCalls(self.desk, self.wakes, clock=lambda: self.now, state_dir=self.tmp.name)

    def test_a_ready_call_is_handed_to_the_tick_once(self):
        self.keeper.heard("example", "call.notes_ready")
        self.keeper.once()
        pending = self.keeper.pending("example")
        self.assertEqual([(c["record"], c["date"], c["parts"]) for c in pending],
                         [("rec-29", "2026-11-29", ["notes", "transcript"]), ("rec-29a", "2026-11-29", ["notes"])])
        self.assertEqual(self.wakes.rung, [("example", "event")])
        self.assertEqual(self.keeper.record("example", [{"record": c["record"], "outcome": "started"} for c in pending]), 2)
        self.keeper.once()
        self.assertEqual(self.keeper.pending("example"), [], "handed over: not again")
        again = meetcalls.MeetCalls(self.desk, self.wakes, clock=lambda: self.now, state_dir=self.tmp.name)
        again.heard("example")
        again.once()
        self.assertEqual(again.pending("example"), [], "a restart remembers what was handed over")

    def test_a_part_written_later_makes_the_call_ready_again(self):
        self.fake.artifacts["rec-29"]["transcripts"] = [{"state": "STARTED"}]
        self.keeper.heard("example")
        self.keeper.once()
        self.assertNotIn("rec-29", [c["record"] for c in self.keeper.pending("example")], "the transcript is minutes away: wait for it")
        self.now += meetcalls.GRACE_SECONDS
        self.keeper.once()
        self.assertIn("rec-29", [c["record"] for c in self.keeper.pending("example")], "not forever")
        self.keeper.record("example", [{"record": "rec-29", "outcome": "started"}])
        self.fake.artifacts["rec-29"]["transcripts"] = [{"state": "FILE_GENERATED", "docsDestination": {"document": TRANSCRIPT_DOC}}]
        self.keeper.once()
        self.assertEqual([c["parts"] for c in self.keeper.pending("example") if c["record"] == "rec-29"], [["notes", "transcript"]])

    def test_without_a_call_on_the_calendar_meet_is_not_asked(self):
        self.fake.events["primary"] = []
        self.keeper.once()
        self.assertFalse(any("meet.googleapis.com" in c[1] for c in self.fake.calls), "outside a call's window: only the calendar")
        self.assertEqual(self.keeper.pending("example"), [])

    def test_a_call_on_the_calendar_opens_the_window(self):
        self.keeper.once()
        self.assertTrue(any("meet.googleapis.com" in c[1] for c in self.fake.calls), "a Meet call ended within the window: checked")
        self.assertTrue(self.keeper.pending("example"))

    def test_the_tick_results_are_held_to_their_shape(self):
        self.assertIsNone(meetcalls.parse_results({"results": [{"record": "../x", "outcome": "started"}]}))
        self.assertIsNone(meetcalls.parse_results({"results": [{"record": "rec-29", "outcome": "done"}]}))
        self.assertEqual(meetcalls.parse_results({"results": []}), [])


def meet_message(message_id, ce_type, data):
    return {"ackId": f"ack-{message_id}", "message": {"messageId": message_id, "publishTime": "2026-11-30T03:05:00Z",
                                                      "attributes": {"ce-type": ce_type, "ce-time": "2026-11-30T03:04:00Z",
                                                                     "ce-source": "//workspaceevents.googleapis.com/subscriptions/sub-1"},
                                                      "data": base64.b64encode(json.dumps(data).encode()).decode()}}


class EventsBroker(AlertsBroker):
    def __init__(self, google, keeper):
        super().__init__()
        self.google, self.meet_calls = google, keeper


class Events(DeskCase):
    def setUp(self):
        super().setUp()
        self.wakes = Wakes()
        self.keeper = meetcalls.MeetCalls(self.desk, self.wakes, clock=lambda: 1796011200.0, state_dir=self.tmp.name)
        self.broker = EventsBroker(self.desk, self.keeper)

    def puller(self, http, source=MEET_SOURCE):
        cfg = relay.parse_events_config(registry(source, businesses=("example",)), {"example"})
        router = relay.Router(self.broker, cfg, self.broker.event_tickets, clock=lambda: 1796011200.0)
        return pubsub.PubSubPuller(self.broker, "example", cfg.businesses["example"]["meet"], router, sources=cfg.businesses["example"],
                                   tokens=lambda business, scopes: "ya29." + "p" * 40, http=http, clock=lambda: 1796011200.0, sleep=lambda _s: None,
                                   state_dir=self.tmp.name)

    def test_the_registry_takes_a_meet_source_and_holds_it_to_work(self):
        cfg = relay.parse_events_config(registry(MEET_SOURCE, businesses=("example",)), {"example"})
        source = cfg.businesses["example"]["meet"]
        self.assertEqual((source.topic, source.mailbox), (TOPIC, "default"))
        for bad in (dict(MEET_SOURCE, rules=[{"when": {}, "then": ["money"]}]), dict(MEET_SOURCE, topic=""), dict(MEET_SOURCE, alerts_as="x"),
                    {**MEET_SOURCE, "class": "money"}):
            with self.assertRaises(relay.EventsConfigError):
                relay.parse_events_config(registry(bad, businesses=("example",)), {"example"})

    def test_meets_events_are_written_down_and_the_call_checked_at_once(self):
        held = [meet_message("m1", "google.workspace.meet.conference.v2.ended", {"conferenceRecord": {"name": "conferenceRecords/rec-29"}}),
                meet_message("m2", "google.workspace.meet.smartNote.v2.fileGenerated",
                             {"smartNote": {"name": "conferenceRecords/rec-29/smartNotes/n1"}}),
                meet_message("m3", "google.workspace.meet.participant.v2.joined", {"participantSession": {"name": "x"}})]
        bus = PubSub(held)
        puller = self.puller(bus)
        self.assertEqual(puller.once(), "pulled")
        events = self.broker.sessions.of("event.received")
        self.assertEqual([(e["payload"]["type"], e["payload"]["subject"]) for e in events],
                         [("call.ended", "call/rec-29"), ("call.notes_ready", "call/rec-29")])
        self.assertEqual(events[0]["payload"]["facts"], [{"name": "kind", "value": "ended"}, {"name": "account", "value": "default"}])
        self.assertEqual(len(bus.acked), 3, "a message that is no Meet event is acknowledged too: it never blocks the rest")
        self.assertTrue(self.keeper.nudge.is_set(), "the keeper checks now")
        self.assertGreater(self.keeper.watch_until["example"], 1796011200.0)

    def test_the_subscription_is_made_on_the_meet_scope_then_renewed(self):
        puller = self.puller(PubSub([]))
        puller.once()
        (made,) = [c for c in self.fake.workspace_calls if c[0] == "POST"]
        body = made[2]
        self.assertEqual(body["targetResource"], "//cloudidentity.googleapis.com/users/112233445566778899")
        self.assertEqual(body["notificationEndpoint"], {"pubsubTopic": TOPIC})
        self.assertEqual(sorted(body["eventTypes"]), sorted(pubsub.MEET_EVENT_TYPES))
        self.assertEqual(body["payloadOptions"], {"includeResource": False}, "the event names the call; the words stay in Meet")
        puller.last_watch = None
        puller.once()
        renewed = [c for c in self.fake.workspace_calls if c[0] == "PATCH"]
        self.assertEqual(renewed[0][3], {"updateMask": "ttl"})
        self.assertEqual(renewed[0][2], {"ttl": "0s"}, "the longest Google allows")
        hosts = {urllib.parse.urlsplit(c[1]).netloc for c in self.fake.calls}
        self.assertLessEqual(hosts, set(gd.HOSTS))

    def test_a_subscription_already_there_is_found_not_doubled(self):
        first = self.puller(PubSub([]))
        first.once()
        os.remove(os.path.join(self.tmp.name, pubsub.MEET_SUBSCRIPTIONS_NAME))
        second = self.puller(PubSub([]))
        second.once()
        self.assertEqual(len(self.fake.subscriptions), 1)
        self.assertEqual(second._kept_subscription(), "subscriptions/sub-1")

    def test_a_suspended_subscription_is_reactivated(self):
        puller = self.puller(PubSub([]))
        puller.once()
        self.fake.subscriptions["subscriptions/sub-1"]["state"] = "SUSPENDED"
        puller.last_watch = None
        puller.once()
        self.assertTrue(any(c[1].endswith(":reactivate") for c in self.fake.workspace_calls))

    def test_a_lifecycle_event_renews_at_once(self):
        puller = self.puller(PubSub([meet_message("m9", "google.workspace.events.subscription.v1.expirationReminder", {"subscription": {"name": "subscriptions/sub-1"}})]))
        puller.once()
        self.assertIsNone(puller.last_watch, "renewed on the next pull")


if __name__ == "__main__":
    unittest.main()
