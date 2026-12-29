"""Calls someone did not agree to have noted (broker/callconsent.py;
docs/desk.md, "Consent"): what Google's Meet wrote of one is never read, as
a call's record or as a file, whoever asks. Against the stand-in for Google
of test_meet_calls.py; no real call, no real account.

    python3 -m unittest discover -s broker/tests -p test_call_consent.py -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import callconsent  # noqa: E402
import google_desk as gd  # noqa: E402
import test_closed_folders as C  # noqa: E402  (its stand-in Drive; not its tests again)
from test_call_people import CODE, NOW, StubSessions  # noqa: E402
from test_google import DOC, NOTES_DOC, TRANSCRIPT_DOC, desk, write_credentials  # noqa: E402
from test_meet_calls import MeetGoogle, meet_config  # noqa: E402

CONSENT = "/v1/session/desk/consent"
OPEN_NOTES, SHUT_NOTES, KEYS = "1OpenCallNotes000001", "1ShutCallNotes000001", "1NamedLikeSecrets001"
WORDS_OF_IT = "we ship Monday"           # in the transcript Meet wrote of the founders' call (rec-29)
AT = NOW + 9000                         # 2026-11-30 02:30 UTC: while rec-29 was on


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp, self.state = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.state.cleanup)
        write_credentials(self.tmp.name)
        self.fake = MeetGoogle()
        self.desk = desk(config=meet_config(), fake=self.fake, directory=self.tmp.name, now=AT + 7200)
        self.live, self.at = "rec-29", AT
        self.desk.consent = self.consent = self.make()

    def make(self):
        return callconsent.CallConsent(self.desk, self.state.name, clock=lambda: self.at, find=lambda business, code: self.live)

    def read(self, what, **args):
        return self.desk.read("example", what, args)

    def call(self, record="rec-29"):
        return next(c for c in self.read("calls", since="2026-11-28")["calls"] if c["record"] == record)


class Withheld(Case):
    def test_a_call_nobody_spoke_of_reads_as_before(self):
        self.assertIn(WORDS_OF_IT, self.read("meeting", record="rec-29")["meeting"]["text"])
        self.assertEqual((self.call()["transcript"], "consent" in self.call()), ("ready", False))

    def test_no_word_of_a_refused_call_is_read_and_that_it_happened_is(self):
        for word, told in (("asking", "nothing"), ("part", "part"), ("nothing", "nothing")):
            with self.subTest(word=word):
                self.assertTrue(self.consent.say("example", CODE, word))
                self.assertIsNone(self.read("meeting", record="rec-29")["meeting"])
                for args in ({"date": "2026-11-29"}, {"date": "2026-11-29", "every": True}, {}):
                    self.assertNotIn(WORDS_OF_IT, json.dumps(self.read("meeting", **args)), args)
                found = self.call()
                self.assertEqual((found["notes"], found["transcript"], found["consent"], "participants" in found), ("none", "none", told, False))

    def test_the_files_meet_wrote_are_not_read_from_drive_either(self):
        self.assertIn(WORDS_OF_IT, self.read("file", file_id=TRANSCRIPT_DOC)["file"]["text"])
        self.consent.say("example", CODE, "nothing")
        # Asked for straight away, before any list of calls taught the broker which files they are.
        for file_id in (TRANSCRIPT_DOC, NOTES_DOC):
            with self.assertRaises(gd.Refusal):
                self.read("file", file_id=file_id)
        self.assertIn("Plan", self.read("file", file_id=DOC)["file"]["text"], "the company's other files read as before")

    def test_another_call_of_the_same_day_reads_as_before(self):
        self.live = "rec-29"
        self.consent.say("example", CODE, "nothing")
        others = [c for c in self.read("calls", since="2026-11-20")["calls"] if c["record"] != "rec-29"]
        self.assertTrue(others)
        self.assertFalse(any("consent" in c for c in others))


class BothGuards(unittest.TestCase):
    """A call's "no" and the folders and files closed by their name (test_closed_folders.py): each holds whatever the other says."""

    def setUp(self):
        C.Closed.setUp(self)
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)
        # Meet's notes of one call in an open folder, of another in the closed one, and two files that are no call's.
        self.tree.update({OPEN_NOTES: ("Team sync - Notes by Gemini", gd.GOOGLE_DOC, C.TEAM), SHUT_NOTES: ("Buyout call - Notes by Gemini", gd.GOOGLE_DOC, C.ONE),
                          KEYS: ("secrets.yml", gd.GOOGLE_DOC, C.TEAM)})
        self.admin.sees |= {OPEN_NOTES, KEYS}
        self.nick.sees |= {OPEN_NOTES, SHUT_NOTES}
        self.consent = self.desk.consent = callconsent.CallConsent(self.desk, self.state.name, clock=lambda: AT, find=lambda business, code: "rec-1")

    def why(self, file_id, account="nick"):
        try:
            self.desk.read("example", "file", {"file_id": file_id}, (account,))
        except gd.Refusal as refusal:
            return refusal.why
        return "read"

    def refuse(self, *files):
        self.consent.say("example", CODE, "nothing")
        self.consent.withhold("example", {"name": "conferenceRecords/rec-1"}, files)

    def test_with_no_word_about_a_call_the_closed_folder_holds_and_the_rest_reads(self):
        self.assertEqual((self.why(OPEN_NOTES), self.why(C.PLAN, "default")), ("read", "read"))
        self.assertEqual((self.why(SHUT_NOTES), self.why(C.TOP)), (gd.CLOSED_REFUSAL, gd.CLOSED_REFUSAL))
        self.assertEqual(self.why(KEYS, "default"), gd.CREDENTIAL_REFUSAL)

    def test_a_no_closes_the_notes_in_an_open_folder_and_opens_nothing_else(self):
        self.refuse(OPEN_NOTES)
        self.assertIn("did not agree to have noted", self.why(OPEN_NOTES))
        self.assertIn("did not agree to have noted", self.why(OPEN_NOTES, "default"), "through whichever account")
        self.assertEqual((self.why(SHUT_NOTES), self.why(C.TOP)), (gd.CLOSED_REFUSAL, gd.CLOSED_REFUSAL))
        self.assertEqual(self.why(KEYS, "default"), gd.CREDENTIAL_REFUSAL)
        self.assertEqual(self.why(C.PLAN, "default"), "read")

    def test_notes_under_both_stay_closed_when_either_goes(self):
        self.refuse(SHUT_NOTES)
        self.assertNotEqual(self.why(SHUT_NOTES), "read")
        # A founder moves them out of the closed folder: the "no" still holds, also under another name.
        self.tree[SHUT_NOTES] = ("Buyout call, renamed", gd.GOOGLE_DOC, C.TEAM)
        self.desk.monotonic = lambda: 1000.0 + 10 * gd.CLOSED_SECONDS
        self.assertIn("did not agree to have noted", self.why(SHUT_NOTES))
        # Back in the closed folder with the "no" gone: the folder still holds.
        self.tree[SHUT_NOTES] = ("Buyout call - Notes by Gemini", gd.GOOGLE_DOC, C.ONE)
        self.consent.entries.clear()
        self.desk.monotonic = lambda: 1000.0 + 20 * gd.CLOSED_SECONDS
        self.assertEqual(self.why(SHUT_NOTES), gd.CLOSED_REFUSAL)


class Kept(Case):
    def test_a_no_is_final_and_a_yes_after_the_question_is_not_a_no(self):
        self.consent.say("example", CODE, "asking")
        self.consent.say("example", CODE, "part")
        self.assertEqual(self.call()["consent"], "part")
        self.consent.say("example", CODE, "nothing")
        self.consent.say("example", CODE, "part")
        self.assertEqual(self.call()["consent"], "nothing")
        self.assertEqual(len(self.consent.entries), 1)

    def test_asked_in_doubt_and_all_the_companys_after_all(self):
        self.consent.say("example", CODE, "asking")
        self.consent.say("example", CODE, "company")
        self.assertNotIn("consent", self.call())
        for word in ("part", "nothing"):
            self.consent.say("example", CODE, word)
            self.consent.say("example", CODE, "company")
            self.assertEqual(self.call()["consent"], word, "it takes back a question, never an answer")

    def test_it_outlives_a_restart_and_holds_no_name_and_no_word(self):
        self.consent.say("example", CODE, "nothing")
        self.call()
        with open(os.path.join(self.state.name, callconsent.STATE_NAME), encoding="utf-8") as handle:
            kept = json.load(handle)["calls"]
        self.assertEqual(set(kept[0]), {"business", "code", "record", "from", "at", "word", "files"})
        self.assertEqual(sorted(kept[0]["files"]), sorted([NOTES_DOC, TRANSCRIPT_DOC]))
        self.desk.consent = self.make()
        self.assertEqual(self.call()["consent"], "nothing")

    def test_a_file_it_cannot_read_closes_every_calls_record(self):
        with open(os.path.join(self.state.name, callconsent.STATE_NAME), "w", encoding="utf-8") as handle:
            handle.write('{"calls": [{"business"')
        self.desk.consent = self.make()
        self.assertTrue(self.desk.consent.broken)
        self.assertIsNone(self.read("meeting", record="rec-29")["meeting"], "whose no was in it is not known")
        self.assertFalse(self.desk.consent.say("example", CODE, "part"), "and the file is left for a person to look at")

    def test_said_while_google_did_not_answer_is_matched_by_time_and_code(self):
        self.live = None
        self.fake.records[0]["space"] = "spaces/space-founders"
        self.consent.say("example", CODE, "nothing")
        self.assertIsNone(self.consent.entries[0]["record"])
        self.assertEqual(self.call()["consent"], "nothing")
        self.assertEqual(self.consent.entries[0]["record"], "rec-29")

    def test_another_code_at_the_same_time_is_another_call(self):
        self.live = None
        self.fake.records[0]["space"] = "spaces/space-founders"
        self.consent.say("example", "zzz-zzzz-zzz", "nothing")
        self.assertNotIn("consent", self.call())

    def test_a_code_that_cannot_be_read_counts_as_the_same(self):
        self.live = None
        self.fake.records[0].pop("space", None)
        self.consent.say("example", "zzz-zzzz-zzz", "nothing")
        self.assertEqual(self.call()["consent"], "nothing")

    def test_another_business_is_not_touched(self):
        self.consent.say("other", CODE, "nothing")
        self.assertNotIn("consent", self.call())


class Route(Case):
    def setUp(self):
        super().setUp()
        grants = broker.SessionGrants()
        self.mine = grants.issue("example", "9001", "1", "call:2026-11-29", NOW + 3600, NOW, purpose=broker.DESK_PURPOSE)
        self.writer = grants.issue("example", "9002", "1", "ticket:1", NOW + 3600, NOW)
        self.lines = []
        self.port = broker.SessionPort(desk=StubSessions(grants), clock=lambda: NOW, log=lambda **f: self.lines.append(f), consent=self.consent)

    def say(self, grant, body):
        return self.port.handle("POST", CONSENT, {"authorization": f"Bearer {grant}"}, "192.0.2.10", json.dumps(body).encode())

    def test_the_desk_says_it_and_the_call_is_closed_at_once(self):
        self.assertEqual(self.say(self.mine, {"schema": 1, "code": CODE, "word": "nothing"}), (200, {"schema": 1, "word": "nothing"}))
        self.assertEqual(self.call()["consent"], "nothing")
        self.assertNotIn(CODE, json.dumps(self.lines))

    def test_only_a_desk_and_only_these_words(self):
        self.assertEqual(self.say(self.writer, {"code": CODE, "word": "nothing"})[0], 404, "a ghost can neither close a call nor open one")
        for body in ({}, {"code": CODE}, {"code": CODE, "word": "yes"}, {"code": "x", "word": "part"}, {"code": CODE, "word": "part", "business": "other"}):
            self.assertEqual(self.say(self.mine, body)[0], 400, body)

    def test_one_that_could_not_be_kept_is_said_again(self):
        self.consent.path = os.path.join(self.state.name, "gone", "file.json")
        self.assertEqual(self.say(self.mine, {"code": CODE, "word": "asking"})[0], 503)


if __name__ == "__main__":
    unittest.main()
