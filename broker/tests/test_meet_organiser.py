"""A call read on the connection of its organiser (google_desk.py; docs/google.md,
"Several accounts" and "When Meet's API names no notes").

2026-12-08: a company's calls are organised by a founder's own connection
(`nick`); the business's admin account is `default`. The wrap-up's list of
calls counted 1 of 8 calls since 11-29 as written, while the call of 12-07
had its notes and transcript in the founder's Drive and on the calendar
event. Two causes, each tested here:

- The `calls` read kept the first account's view of a conference record,
  `default` first: a call the admin account also listed, with no parts it
  could see, hid the organiser's written notes. Now every connection is
  asked and the view with the most written parts wins, on its account.
- Meet's API (`smartNotes`, `transcripts`) can name nothing while Gemini's
  Docs exist: the Docs attached to the call's calendar event, then the
  organiser's Meet Recordings folder, are read instead, and each part says
  where it came from (`sources`).

Synthetic stand-ins for Google, one per account; never the real ones.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
from test_google import CONFIG, NOTES, FakeGoogle, desk, write_credentials  # noqa: E402
from test_google_accounts import Accounts, write_account  # noqa: E402

GEMINI_NOTES = "doc-gemini-notes-07"
GEMINI_TRANSCRIPT = "doc-gemini-trans-07"
# 12:00 on 2026-11-29 in Los Angeles (20:00 UTC): the founders' call, organised by `nick`.
RECORD = {"name": "conferenceRecords/rec-org", "startTime": "2026-11-29T20:00:00Z", "endTime": "2026-11-29T20:45:00Z", "space": "spaces/space-org"}
CODE = "org-call-now"


class Organiser(FakeGoogle):
    """One account's Google: its own conference records and artifacts, its
    primary calendar, and a Drive whose list answers the Meet Recordings
    folder and the Docs created in it by their `createdTime`."""

    def __init__(self, artifacts=None, attachments=None, recordings=False):
        super().__init__()
        self.records = [copy.deepcopy(RECORD)]
        self.artifacts = {"rec-org": artifacts or {"smartNotes": [], "transcripts": []}}
        self.spaces = {"space-org": CODE}
        self.events = {"primary": []}
        if attachments is not None:
            self.events["primary"].append({
                "id": "evtorg00001", "summary": "Founders sync", "start": {"dateTime": "2026-11-29T12:00:00-08:00"},
                "end": {"dateTime": "2026-11-29T12:45:00-08:00"}, "hangoutLink": f"https://meet.google.com/{CODE}",
                "organizer": {"email": "nick@example.com"}, "attachments": attachments})
        self.recordings = recordings
        for file_id, name, text in ((GEMINI_NOTES, "Founders sync - 2026/11/29 12:00 PST - Notes by Gemini", "Decided: launch the trial page.\n"),
                                    (GEMINI_TRANSCRIPT, "Founders sync - 2026/11/29 12:00 PST - Transcript", "Nick: launch the trial page.\n")):
            self.files[file_id] = {"name": name, "mimeType": gd.GOOGLE_DOC, "parents": [NOTES], "size": "100", "text": text,
                                   "createdTime": "2026-11-29T20:46:00Z"}

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if parts.netloc == "www.googleapis.com" and parts.path == "/drive/v3/files" and method == "GET":
            q = query.get("q", "")
            if "name = 'Meet Recordings'" in q:
                self.calls.append((method, url, dict(headers), body))
                return self.ok({"files": [{"id": NOTES}] if self.recordings else []})
            if f"'{NOTES}' in parents" in q and "createdTime" in q:
                self.calls.append((method, url, dict(headers), body))
                lower, upper = q.split("createdTime >= '")[1][:19], q.split("createdTime < '")[1][:19]
                found = [dict(self.meta(f), createdTime=v["createdTime"]) for f, v in self.files.items()
                         if NOTES in v["parents"] and v.get("createdTime") and lower <= v["createdTime"][:19] < upper]
                return self.ok({"files": found if self.recordings else []})
        return super().__call__(method, url, headers, body, timeout)


WRITTEN = {"smartNotes": [{"state": "FILE_GENERATED", "docsDestination": {"document": GEMINI_NOTES}}],
           "transcripts": [{"state": "FILE_GENERATED", "docsDestination": {"document": GEMINI_TRANSCRIPT}}]}
ATTACHED = [{"fileId": GEMINI_NOTES, "title": "Founders sync - 2026/11/29 12:00 PST - Notes by Gemini"},
            {"fileId": GEMINI_TRANSCRIPT, "title": "Founders sync - 2026/11/29 12:00 PST - Transcript"}]


class OrganiserCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        write_account(self.tmp.name, marking={"none": True})
        self.both = ("default", "nick")

    def google(self, default, nick, config=CONFIG):
        self.default, self.nick = default, nick
        self.desk = desk(config=config, fake=Accounts(default, nick), directory=self.tmp.name)

    def calls(self):
        return self.desk.read("example", "calls", {"since": "2026-11-29", "until": "2026-11-29"}, self.both)["calls"]

    def every(self):
        return self.desk.read("example", "meeting", {"date": "2026-11-29", "every": True}, self.both)["meeting"]


class OnTheOrganisersConnection(OrganiserCase):
    def test_a_call_nick_organised_is_read_on_nick_though_default_lists_it_too(self):
        # The admin account sees the conference record but none of its parts; the organiser sees both.
        self.google(Organiser(), Organiser(artifacts=WRITTEN))
        calls = self.calls()
        self.assertEqual([(c["record"], c["account"], c["notes"], c["transcript"]) for c in calls], [("rec-org", "nick", "ready", "ready")])
        self.assertEqual(calls[0]["sources"], {"notes": "meet api", "transcript": "meet api"})
        found = self.every()
        self.assertEqual([c["account"] for c in found["calls"]], ["nick"])
        self.assertIn("Decided: launch the trial page.", found["text"])
        self.assertIn("Nick: launch the trial page.", found["text"])

    def test_the_order_of_the_connections_does_not_matter(self):
        self.google(Organiser(artifacts=WRITTEN), Organiser())
        self.assertEqual([(c["account"], c["notes"]) for c in self.calls()], [("default", "ready")])


class WhenMeetNamesNoParts(OrganiserCase):
    def test_the_docs_on_the_calls_calendar_event(self):
        # Meet's API names nothing on either connection; Gemini attached its Docs to nick's event.
        self.google(Organiser(), Organiser(attachments=ATTACHED))
        calls = self.calls()
        self.assertEqual([(c["account"], c["notes"], c["transcript"]) for c in calls], [("nick", "ready", "ready")])
        self.assertEqual(calls[0]["sources"], {"notes": "calendar attachment", "transcript": "calendar attachment"})
        found = self.every()
        self.assertEqual(found["calls"][0]["sources"], {"notes": "calendar attachment", "transcript": "calendar attachment"})
        text = found["text"]
        self.assertLess(text.index("# Notes"), text.index("# Transcript"))
        self.assertIn("Decided: launch the trial page.", text)
        self.assertEqual(text.count("Decided: launch the trial page."), 1, "a Doc read as a part is not read again as an attachment")

    def test_the_docs_in_the_organisers_meet_recordings(self):
        self.google(Organiser(), Organiser(recordings=True))
        calls = self.calls()
        self.assertEqual([(c["account"], c["notes"], c["transcript"]) for c in calls], [("nick", "ready", "ready")])
        self.assertEqual(calls[0]["sources"], {"notes": "drive", "transcript": "drive"})
        self.assertIn("Nick: launch the trial page.", self.every()["text"])

    def test_a_doc_of_another_time_is_not_this_calls(self):
        nick = Organiser(recordings=True)
        for file_id in (GEMINI_NOTES, GEMINI_TRANSCRIPT):
            nick.files[file_id]["createdTime"] = "2026-11-29T05:00:00Z"
        self.google(Organiser(), nick)
        self.assertEqual([(c["notes"], c["transcript"], c["sources"]) for c in self.calls()], [("none", "none", {})])
        self.assertIsNone(self.every())

    def test_a_call_that_took_place_with_nothing_written_says_how_many_joined(self):
        # Its notes may be kept elsewhere (a Claude Team export): the wrap-up's line says so, never a silent skip.
        nick = Organiser()
        nick.people = {"rec-org": 3}
        self.google(Organiser(), nick)
        calls = self.calls()
        self.assertEqual([(c["notes"], c["transcript"], c["participants"]) for c in calls], [("none", "none", 3)])
        self.assertNotIn("participants/p", str(calls), "a count, never who")
        self.google(Organiser(), Organiser(artifacts=WRITTEN))
        self.assertNotIn("participants", self.calls()[0], "asked only when nothing is written")

    def test_meets_own_parts_come_first(self):
        self.google(Organiser(), Organiser(artifacts=WRITTEN, attachments=ATTACHED, recordings=True))
        self.assertEqual(self.calls()[0]["sources"], {"notes": "meet api", "transcript": "meet api"})


if __name__ == "__main__":
    unittest.main()
