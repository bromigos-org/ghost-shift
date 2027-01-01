"""Known ticket references through the desk action and the real call record."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "desk"))

import deskd
import livecall
from agentlib import desk, wrapup


class KnownTicketLink(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        call = deskd.Call(str(self.home))
        board = deskd.Board(str(self.home / "shown"), call)
        artifacts = deskd.Artifacts(str(self.home / "out"), None, board)
        self.api = deskd.Desk(str(self.home), call, board, artifacts, None, None)
        self.addCleanup(self.api.close)
        transcript = livecall.Transcript(str(self.home / "transcript.md"))
        extractor = livecall.Extractor(transcript, "123.1")
        self.live = self.api.live = livecall.LiveCall(transcript, extractor, board=board, date=call.date,
                                                      members=["Pat"])
        self.path = self.home / "out" / "live.json"
        self.add_action("Fix the calendar export")
        self.add_action("Update the call notes")

    def add_action(self, title):
        self.live.hear("Pat", title)
        line = len(self.live.transcript.snapshot())
        [(item, what)] = self.live.extractor.apply([
            {"op": "add", "type": "action", "title": title, "quote": title, "line": line,
             "speaker": "Pat", "owner": "Pat", "certainty": "explicit"},
        ])
        self.live.changed(item, what)

    def link(self, item="live/123.1/1", ticket="TEAM-42"):
        return self.api.handle("link", {"item": item, "ticket": ticket})

    def read_record(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_known_ticket_is_saved_without_filing_again(self):
        with mock.patch.object(deskd, "broker_call", side_effect=AssertionError("unexpected broker request")):
            answer = self.link()
            self.assertTrue(answer["ok"], answer)
            self.api.handle("ticket", {"item": "live/123.1/1", "ticket": {"title": "Fix the calendar export"}})
        self.assertFalse((self.home / "tickets.json").exists())
        self.assertEqual(self.api.tickets, {})
        self.api.write_live()
        item = desk.live_items(self.read_record())[0]
        self.assertEqual(item["ref"], "TEAM-42")
        self.assertIsNone(item["ticket"])
        wrap = wrapup.reconcile({"items": []}, [item], "Pat: Fix the calendar export")
        self.assertTrue(wrap["items"][0]["live_filed"])
        self.assertEqual(wrap["uncaptured"], [])

    def test_link_and_concurrent_live_record_update_are_both_saved(self):
        start = threading.Barrier(2, timeout=5)

        def update_record():
            start.wait()
            self.live.ticket_moved("live/123.1/2", 1, "started", "TEAM-43")
            self.api.write_live()

        with ThreadPoolExecutor(max_workers=1) as pool:
            update = pool.submit(update_record)
            start.wait()
            answer = self.link()
            self.assertTrue(answer["ok"], answer)
            update.result(timeout=5)
        self.api.write_live()
        first, second = self.read_record()["items"]
        self.assertEqual(first["ref"], "TEAM-42")
        self.assertEqual((second["ref"], second["ticket"], second["state"]), ("TEAM-43", 1, "started"))
        self.assertEqual(second["quote"], "Update the call notes")

    def test_rejects_invalid_ref_foreign_item_and_conflicting_link(self):
        for item, ticket in [("live/123.1/1", "TEAM-0"), ("live/124.1/1", "TEAM-42")]:
            with self.subTest(item=item, ticket=ticket):
                self.assertFalse(self.link(item, ticket)["ok"])
        self.assertTrue(self.link()["ok"])
        self.assertTrue(self.link()["ok"])
        self.assertFalse(self.link(ticket="TEAM-43")["ok"])
        self.api.write_live()
        first = self.read_record()["items"][0]
        self.assertEqual((first["ref"], first["version"]), ("TEAM-42", 2))
