"""The coordinator's seat reads a company's calls and documents (seatreads.py;
docs/google.md, "The coordinator's reads"): taken from the session store as
the relay writer, answered from the business's Google connection through the
desk's own rules, posted back. Read only: customer data stays out, long
text comes in numbered parts, and each read is one log line `by:
coordinator` without a title, a name or a word. Against the stand-in for
Google of test_meet_calls.py.

    python3 -m unittest discover -s broker/tests -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import seatreads as SR  # noqa: E402
from test_google import CUSTOMER_DOC, CUSTOMER_WORDS, DOC, SECRET_WORDS, desk, write_credentials  # noqa: E402
from test_meet_calls import MeetGoogle, meet_config  # noqa: E402

READ_ID = "srd_" + "0a" * 12


class Named(MeetGoogle):
    """Meet's participants of each call, by the names Meet shows."""

    def __init__(self):
        super().__init__()
        self.roster = {"rec-29": [{"signedinUser": {"user": "users/1001", "displayName": "Nick Founder"}},
                                  {"anonymousUser": {"displayName": "Guest Investor"}},
                                  {"phoneUser": {"displayName": "+1 555-***-**12"}},
                                  {"signedinUser": {"user": "users/1002", "displayName": "someone@example.com"}}]}

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        pieces = parts.path.split("/")
        if parts.netloc == "meet.googleapis.com" and len(pieces) == 5 and pieces[4] == "participants" and pieces[3] in self.roster:
            self.calls.append((method, url, dict(headers), body))
            return self.ok({"participants": self.roster[pieces[3]]})
        return super().__call__(method, url, headers, body, timeout)


class Store:
    """The store's writers' port as the reader sees it: reads waiting, answers kept."""

    def __init__(self, reads=None, status=200):
        self.reads, self.status, self.sent = list(reads or []), status, []

    def __call__(self, method, path, business, body=None):
        self.sent.append((method, path, business, body))
        if method == "GET":
            reads, self.reads = self.reads, []
            return self.status, {"schema": 1, "reads": reads} if self.status == 200 else None
        return 200, {"schema": 1, "status": "kept"}


class SeatReadCase(unittest.TestCase):
    config = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = Named()
        self.desk = desk(config=self.config or meet_config(), fake=self.fake, directory=self.tmp.name)
        self.logs = []
        self.reader = SR.SeatReader(self.desk, None, ["example"], log=lambda **f: self.logs.append(f))

    def read(self, op, **args):
        return self.reader.answer("example", op, args)


class TrackerError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Tracker:
    """A tracker client as the reader sees it: `describe` answers as told."""

    def __init__(self, answer, business="tracked"):
        self.sites, self.answer, self.asked = {business: object()}, answer, []

    def describe(self, *asked):
        self.asked.append(asked)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


ASKED = {"tracker": "plane", "project": "ACME", "item": "66666666-6666-4666-8666-66666666666b", "ref": "ACME-7"}


class Tickets(unittest.TestCase):
    """One ticket's description, for a business with a tracker and no Google."""

    def reader(self, answer):
        self.plane = Tracker(answer)
        google = type("Google", (), {"sites": {}})()
        return SR.SeatReader(google, None, ["tracked"], log=lambda **f: None, desks={"plane": (self.plane, TrackerError), "linear": (Tracker(None, "other"), TrackerError)})

    def test_the_description_alone(self):
        reader = self.reader(("Why: it crashes.", False))
        self.assertEqual(reader.answer("tracked", "ticket", dict(ASKED)), {"status": "ok", "data": {"text": "Why: it crashes.", "truncated": False}})
        self.assertEqual(self.plane.asked, [("tracked", "ACME", ASKED["item"], "ACME-7")])
        self.assertEqual(reader.answer("tracked", "documents", {}), {"status": "failed", "why": "no_google_for_business"})

    def test_what_is_not_an_item_is_never_asked_of_the_tracker(self):
        reader = self.reader(("x", False))
        for bad in ({}, {**ASKED, "ref": "OPS-7"}, {**ASKED, "ref": 7}, {**ASKED, "item": "../members"}, {**ASKED, "more": 1}, {**ASKED, "item": None}):
            self.assertEqual(reader.answer("tracked", "ticket", bad)["status"], "refused", bad)
        self.assertEqual(reader.answer("tracked", "ticket", {**ASKED, "tracker": "linear"}), {"status": "failed", "why": "no_tracker_for_business"})
        self.assertEqual(reader.answer("tracked", "ticket", {**ASKED, "tracker": ["plane"]})["status"], "failed")
        self.assertEqual(self.plane.asked, [])

    def test_gone_and_failed(self):
        self.assertEqual(self.reader(None).answer("tracked", "ticket", dict(ASKED)), {"status": "refused", "why": "ACME-7 is not in the tracker any more"})
        self.assertEqual(self.reader(TrackerError("no_token")).answer("tracked", "ticket", dict(ASKED)), {"status": "failed", "why": "no_token"})


class Cards(unittest.TestCase):
    """One open card as the store's list has it: the store's own question, for a business with Plane."""

    ITEM = {"item": ASKED["item"], "ref": "ACME-7", "title": "Fix the parser"}

    def reader(self, answer, store=None):
        self.plane = Tracker(answer)
        self.plane.card = self.plane.describe
        google = type("Google", (), {"sites": {}})()
        return SR.SeatReader(google, store, ["tracked"], log=lambda **f: None, desks={"plane": (self.plane, TrackerError), "linear": (Tracker(None), TrackerError)})

    def test_the_card_or_that_there_is_none(self):
        self.assertEqual(self.reader(self.ITEM).answer("tracked", "card", {"ref": "ACME-7"}), {"status": "ok", "data": {"item": self.ITEM}})
        self.assertEqual(self.plane.asked, [("tracked", "ACME-7")])
        self.assertEqual(self.reader(None).answer("tracked", "card", {"ref": "ACME-7"}), {"status": "ok", "data": {"item": None}})
        self.assertEqual(self.reader(TrackerError("label_not_known")).answer("tracked", "card", {"ref": "ACME-7"}), {"status": "failed", "why": "label_not_known"})

    def test_what_is_no_number_or_another_companys_is_never_asked(self):
        reader = self.reader(self.ITEM)
        for bad in ({}, {"ref": 7}, {"ref": "acme-7"}, {"ref": "../members"}, {"ref": "ACME-7", "project": "ACME"}):
            self.assertEqual(reader.answer("tracked", "card", bad)["status"], "refused", bad)
        self.assertEqual(reader.answer("other", "card", {"ref": "ACME-7"}), {"status": "failed", "why": "no_tracker_for_business"})
        self.assertEqual(self.plane.asked, [])

    def test_a_slow_read_ahead_of_it_does_not_hold_it_up(self):
        """Somebody waits for the card with a short limit, and Google may take a minute."""
        apart = []
        store = Store([{"id": READ_ID, "op": "card", "args": {"ref": "ACME-7"}}])
        reader = self.reader(self.ITEM, store)
        reader._apart = lambda business, read: apart.append((business, read["op"]))
        self.assertEqual(reader.once("tracked", 0), 1)
        self.assertEqual(apart, [("tracked", "card")])


class Meetings(SeatReadCase):
    def test_each_call_with_its_title_who_joined_and_what_is_written(self):
        found = self.read("meetings", since="2026-11-29")
        self.assertEqual(found["status"], "ok", found)
        calls = {c["record"]: c for c in found["data"]["calls"]}
        self.assertEqual(list(calls), ["rec-29a", "rec-29"], "oldest first; a call still on is left out")
        founders = calls["rec-29"]
        self.assertEqual((founders["title"], founders["notes"], founders["transcript"]), ("Founders call", True, True))
        self.assertEqual(founders["joined"], ["Guest Investor", "Nick Founder"], "names only")
        self.assertEqual(founders["phones"], 1, "a phone line is counted, never its number")
        self.assertNotIn("@", json.dumps(found), "never an address")
        self.assertEqual((calls["rec-29a"]["notes"], calls["rec-29a"]["transcript"]), (True, False))

    def test_the_window_is_checked(self):
        self.assertEqual(self.read("meetings")["status"], "refused")
        self.assertEqual(self.read("meetings", since="2026-11-01", until="2026-11-29")["why"],
                         "until: on or after since, at most 14 days after it")
        self.assertEqual(self.read("meetings", since="yesterday")["why"], "since: YYYY-MM-DD")
        self.assertEqual(self.read("meetings", since="2026-11-29", folder="x")["why"], "folder: not an argument of this read")

    def test_an_unknown_op_is_refused(self):
        self.assertEqual(self.reader.answer("example", "mail", {})["status"], "refused")
        self.assertEqual(self.reader.answer("nobody", "meetings", {"since": "2026-11-29"}), {"status": "failed", "why": "no_google_for_business"})


class CustomerCalendar(SeatReadCase):
    """The business marks its main calendar (the organiser's primary) as holding customer data."""
    config = copy.deepcopy(meet_config())
    config["businesses"]["example"]["customer_data"]["calendars"] = ["sales", "main"]

    def test_a_customer_call_has_no_title_no_names_and_no_notes(self):
        calls = {c["record"]: c for c in self.read("meetings", since="2026-11-29")["data"]["calls"]}
        self.assertEqual((calls["rec-29"]["title"], calls["rec-29"]["joined"], calls["rec-29"]["customer_data"]), (None, [], True))
        self.assertNotIn("Nick Founder", json.dumps(calls))
        found = self.read("meeting", record="rec-29")
        self.assertEqual(found["status"], "refused")
        self.assertIn("customer data", found["why"])
        self.assertNotIn("Ship the brief", json.dumps(found))


class Meeting(SeatReadCase):
    def test_the_record_numbered_as_the_wrap_up_numbers_it(self):
        found = self.read("meeting", record="rec-29")["data"]
        lines = found["text"].splitlines()
        self.assertEqual(lines[0], "L0001 | # Notes")
        self.assertIn("L0004 | Ship the brief on Monday.", lines)
        self.assertEqual((found["first_line"], found["last_line"], found["total_lines"], found["next_offset"]), (1, len(lines), len(lines), None))
        self.assertEqual((found["title"], found["record"]), ("Founders call", "rec-29"))

    def test_from_an_offset(self):
        found = self.read("meeting", record="rec-29", offset=4)["data"]
        self.assertTrue(found["text"].startswith("L0004 | Ship the brief on Monday.\n"), found["text"])
        self.assertEqual(found["first_line"], 4)
        self.assertEqual(self.read("meeting", record="rec-29", offset=999)["why"], f"offset: past the last line ({found['total_lines']})")

    def test_a_call_with_nothing_written_is_refused(self):
        self.assertEqual(self.read("meeting", record="rec-nope")["status"], "refused")
        self.assertEqual(self.read("meeting", record="../x")["why"], "record: a call's record, as `meetings` lists it")


class CompanyFiles(SeatReadCase):
    """The report and the archive's list: read only, the job's own checks."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.fake.files[DOC]["ownedByMe"] = True
        self.reader.store = self.store

    def store(self, method, path, business, body=None):
        self.asked.append((method, path))
        if "keep/report" in path:
            return 200, {"items": 3, "groups": []}
        return 200, {"folder_name": "Archive", "items": [{"id": DOC, "title": "Plan", "path": "Work", "archive_why": "old", "noted_at": "2026-11-29T00:00:00Z"},
                                                         {"id": CUSTOMER_DOC, "title": None, "path": "", "archive_why": "old", "noted_at": "2026-11-29T00:00:00Z"}]}

    def test_the_plan_lists_and_moves_nothing(self):
        plan = self.read("archive_plan")["data"]
        self.assertEqual((plan["archive_on"], plan["would_move"], plan["moved"], plan["candidates"]), (False, 1, 0, {"default": 2}))
        self.assertEqual([(f["name"], f["folder"], f["would"], f["reason"]) for f in plan["files"]], [("Plan", "Work", "move", None), (None, "", "stay", "customer_data")])
        self.assertIn("grace_days=0", self.asked[0][1])
        self.assertEqual({m for m, _path in self.asked}, {"GET"})
        self.assertFalse([c for c in self.fake.calls if c[0] in ("PATCH", "DELETE") or (c[0] == "POST" and "/drive/" in c[1])], "nothing in Drive changes")

    def test_the_report_is_the_stores(self):
        self.assertEqual(self.read("files_report")["data"], {"items": 3, "groups": []})
        self.assertEqual(self.asked, [("GET", "/v1/documents/keep/report?accounts=default")])
        self.assertEqual(self.read("files_report", limit=5)["status"], "refused")


class Parts(unittest.TestCase):
    def test_long_text_comes_in_parts_on_line_boundaries(self):
        text = "".join(f"line {n} " + "x" * 990 + "\n" for n in range(1, 61))
        first = SR.part(text, 1)
        self.assertLessEqual(len(first["text"]), SR.PART_CHARS + 20 * 10)
        self.assertEqual((first["first_line"], first["total_lines"]), (1, 60))
        self.assertEqual(first["next_offset"], first["last_line"] + 1)
        seen, offset = [], 1
        while offset:
            chunk = SR.part(text, offset)
            seen += chunk["text"].splitlines()
            offset = chunk["next_offset"]
        self.assertEqual([line.split(" | ")[0] for line in seen], [f"L{n:04d}" for n in range(1, 61)], "every line once, in order")
        self.assertEqual(seen[59], "L0060 | line 60 " + "x" * 990)

    def test_a_line_longer_than_a_part_is_cut(self):
        found = SR.part("a\n" + "y" * (SR.PART_CHARS * 2) + "\nb\n", 2)
        self.assertEqual((found["last_line"], found["next_offset"]), (2, 3))
        self.assertEqual(len(found["text"]), len("L0002 | ") + SR.PART_CHARS + 1)


class Documents(SeatReadCase):
    def test_a_customer_file_is_listed_without_its_name(self):
        files = {f["file_id"]: f for f in self.read("documents", words="plan")["data"]["files"]}
        self.assertEqual(files[DOC]["name"], "Plan")
        self.assertEqual((files[CUSTOMER_DOC]["name"], files[CUSTOMER_DOC]["customer_data"]), (None, True))
        self.assertNotIn("Jane Customer", json.dumps(files))

    def test_words_search_the_text_and_name_searches_the_name(self):
        self.read("documents", words="it's", name="Plan", limit=5)
        sent = [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(u).query)) for m, u, _h, _b in self.fake.calls if u.startswith("https://www.googleapis.com/drive/v3/files?")]
        sent = [q for q in sent if "fullText" in q["q"]]   # beside the look for closed folders
        self.assertIn("fullText contains 'it\\'s'", sent[-1]["q"])
        self.assertIn("name contains 'Plan'", sent[-1]["q"])
        self.assertNotIn("orderBy", sent[-1], "Drive orders a fullText search by relevance and refuses another order")
        self.assertEqual(sent[-1]["pageSize"], "5")
        self.assertEqual(self.read("documents", limit=99)["why"], "limit: 1 to 50")

    def test_a_document_as_numbered_text(self):
        found = self.read("document", file_id=DOC)["data"]
        self.assertEqual(found["text"], "L0001 | Plan\nL0002 | " + SECRET_WORDS + "\n")
        self.assertEqual((found["name"], found["total_lines"], found["next_offset"]), ("Plan", 2, None))

    def test_a_customer_document_is_never_read(self):
        found = self.read("document", file_id=CUSTOMER_DOC)
        self.assertEqual(found["status"], "refused")
        self.assertNotIn(CUSTOMER_WORDS, json.dumps(found))
        self.assertFalse(any(u.endswith(f"/files/{CUSTOMER_DOC}/export") or "alt=media" in u and CUSTOMER_DOC in u
                             for _m, u, _h, _b in self.fake.calls), "its content was never asked of Google")


class FromTheStore(SeatReadCase):
    def test_taken_answered_posted_and_recorded(self):
        store = Store([{"id": READ_ID, "op": "document", "args": {"file_id": DOC}},
                       {"id": "srd_" + "0b" * 12, "op": "document", "args": {"file_id": CUSTOMER_DOC}}])
        self.reader.store = store
        self.assertEqual(self.reader.once("example", wait=0), 2)
        self.assertEqual(store.sent[0][:3], ("GET", "/v1/seat/reads?wait=0", "example"))
        posted = {path: body for method, path, _b, body in store.sent if method == "POST"}
        self.assertEqual(posted[f"/v1/seat/reads/{READ_ID}/result"]["status"], "ok")
        self.assertEqual(posted["/v1/seat/reads/srd_" + "0b" * 12 + "/result"]["status"], "refused")
        lines = [f for f in self.logs if f["event"] == "seat_read"]
        self.assertEqual([(f["by"], f["op"], f["result"]) for f in lines], [("coordinator", "document", "ok"), ("coordinator", "document", "refused")])
        self.assertEqual((lines[0]["lines"], lines[0]["total_lines"]), (2, 2))
        said = json.dumps(self.logs)
        for word in ("Plan", SECRET_WORDS, CUSTOMER_WORDS, DOC):
            self.assertNotIn(word, said, "the log has the op and counts, never a title, an id or a word")

    def test_a_bad_read_id_is_passed_over(self):
        store = Store([{"id": "../../x", "op": "document", "args": {}}])
        self.reader.store = store
        self.assertEqual(self.reader.once("example", wait=0), 0)
        self.assertEqual([m for m, *_ in store.sent], ["GET"])

    def test_a_store_without_the_route_is_asked_again_later(self):
        self.reader.store = Store(status=404)
        self.assertEqual(self.reader.once("example", wait=0), -1)
        self.reader.store = Store(status=503)
        self.assertEqual(self.reader.once("example", wait=0), -2)


if __name__ == "__main__":
    unittest.main()
