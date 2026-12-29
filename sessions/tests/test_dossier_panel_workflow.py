"""Owner and ghost collaborate on an Overnight panel through the real store."""

import json
from pathlib import Path
import unittest

import test_pages as TP
from test_page_rebuild import Rebuild


@unittest.skipUnless(TP.DSN, "SESSIONS_TEST_DSN is not set")
class PanelWorkflow(Rebuild):
    def test_overnight_comment_reply_and_repeated_rebuild(self):
        overnight = json.loads((Path(__file__).resolve().parents[2] / "pages/overnight.json").read_text())
        number = overnight["widgets"][0]
        note = next(w for w in overnight["widgets"] if w["kind"] == "note")

        def widgets(text, hint):
            return [{**number, "hint": hint}, {**note, "options": {"text": text}}]

        status, made = self.ghost_save("panel-first", widgets("One", "First read"), "601.1", name="overnight")
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        endpoint = f"/v1/t/bromigos/pages/{pid}"
        live_url = endpoint + "/live"
        status, comment = self.send("POST", endpoint + "/comments", {
            "schema": 1, "key": TP.key(621), "widget": note["id"], "body": "Can we keep my note?"
        })
        self.assertEqual(status, 200, comment)
        status, opened = self.writer_call("/v1/ghost/page/comments", {"page": pid}, run="602.1", as_="ghost")
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["comments"][0]["number"], comment["number"])
        status, reply = self.writer_call("/v1/ghost/page/comment", {
            "page": pid, "key": "panel-reply", "parent": comment["number"], "body": "Yes, it can stay."
        }, run="602.1", as_="ghost")
        self.assertEqual(status, 200, reply)
        status, edited = self.send("POST", "/v1/t/bromigos/pages", {
            "schema": 1, "key": TP.key(622), "page": pid, "base": 1, "title": "Overnight",
            "widgets": widgets("The owner's note.", "First read")
        })
        self.assertEqual(status, 200, edited)
        for n, hint in [(2, "Second read"), (3, "Third read")]:
            status, saved = self.ghost_save(f"panel-run-{n}", widgets(f"Generated {n}", hint), f"60{n}.1", name="overnight")
            self.assertEqual(status, 200, saved)
        status, live = self.send("GET", live_url, scp=TP.READ)
        self.assertEqual(status, 200, live)
        metric, final_note = live["widgets"]
        self.assertEqual(final_note["options"]["text"], "The owner's note.")
        self.assertEqual((metric["id"], final_note["id"]), (number["id"], note["id"]))
        self.assertEqual((metric["revision"]["number"], final_note["revision"]["number"]), (3, 2))
        self.assertEqual(metric["source"], number["source"])
        self.assertIsNotNone(metric["reading"]["as_of"])
        status, listed = self.send("GET", endpoint + "/comments", scp=TP.READ)
        self.assertEqual(status, 200, listed)
        thread = listed["comments"][0]
        self.assertEqual((thread["widget"], thread["anchor"]), (note["id"], "here"))
        self.assertEqual([(r["by"]["kind"], r["body"]) for r in thread["replies"]], [("ghost", "Yes, it can stay.")])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([PanelWorkflow("test_overnight_comment_reply_and_repeated_rebuild")])
