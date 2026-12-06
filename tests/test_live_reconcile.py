"""The wrap-up reconciles what VECTOR's desk heard while the call was on
(docs/meetings.md, "What was heard live"; agentlib/wrapup.py `reconcile`):
the desk's items reach the call's page by the finish job, are read back only
from the desk workflow's own run, and are matched against the call's record.
A match keeps its ticket and is never filed twice; what the reading missed is
found at the record's line and filed as today; what the record lacks is never
filed. On the synthetic call record of tests/fixtures/portable. Fixtures only."""

from __future__ import annotations

import io
import json
import os
import tarfile
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, FakeGitHub

import desk_finish
import test_call_record as tc
import test_wrapup as tw
from agentlib import desk, meetingread, wrapup

RUN = 7_100_001


def heard(identity, type_, quote, state="said", ref=None, ticket=None, **more):
    return dict({"identity": identity, "type": type_, "title": more.pop("title", quote[:60]), "quote": quote, "speaker": "Founder A",
                 "owner": None, "due": None, "outward": False, "certainty": "explicit", "state": state, "ticket": ticket, "ref": ref}, **more)


HEARD = [
    # Heard live, handed over and started in the call; the reading found it too.
    heard(f"live/{RUN}.1/1", "automation", "the sample trigger should run without manual input each time", "started", "app#77", 1),
    # Heard live; the reading missed it.
    heard(f"live/{RUN}.1/2", "action", "The sample service can read the pinned comment on each demo post", title="Read the pinned comment on each new post"),
    # Heard live and handed over, but the record has no such words.
    heard(f"live/{RUN}.1/3", "action", "rebuild the billing page tonight", "recorded", ticket=2),
    # Taken back in the call.
    heard(f"live/{RUN}.1/4", "action", "the sample agents will have the test instructions", "withdrawn"),
]


class TheCallPage(unittest.TestCase):
    def test_the_items_read_back_exactly_and_only_the_workflows(self):
        body = desk.live_comment("2026-11-29", RUN, 1, desk.live_items({"items": HEARD}))
        self.assertTrue(body.startswith(f"<!-- desk-call-live call=2026-11-29 run={RUN} attempt=1 -->\n"))
        self.assertIn("4 item(s), 2 handed over", body)
        [entry] = desk.live_entries([{"user": {"login": ACTIONS_BOT}, "body": body}])
        self.assertEqual(entry["items"], desk.live_items({"items": HEARD}))
        self.assertEqual(desk.live_entries([{"user": {"login": "someone"}, "body": body}]), [], "only the workflow's")

    def test_hostile_items_are_held_to_their_shape(self):
        bad = [dict(HEARD[0], identity="meeting/2026-11-29/L0001"), dict(HEARD[0], type="order"), dict(HEARD[0], state="done"),
               dict(HEARD[0], quote=""), dict(HEARD[0], ref="javascript:x", ticket=9, title="```<b>x</b>" + "y" * 200)]
        kept = desk.live_items({"items": bad})
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0]["ref"], kept[0]["ticket"], len(kept[0]["title"])), (None, None, 65))
        self.assertEqual(desk.live_items("not a dict"), [])

    def test_a_long_call_stays_under_a_comment(self):
        many = [heard(f"live/{RUN}.1/{n}", "highlight", "word " * 59 + str(n)) for n in range(1, 201)]
        many[150] = dict(many[150], state="started", ref="app#9", ticket=1)
        body = desk.live_comment("2026-11-29", RUN, 1, desk.live_items({"items": many}))
        self.assertLess(len(body), 65_536)
        [entry] = desk.live_entries([{"user": {"login": ACTIONS_BOT}, "body": body}])
        self.assertIn("app#9", [i["ref"] for i in entry["items"]], "what was handed over is kept first")
        self.assertLess(len(entry["items"]), 200)

    def test_the_finish_job_writes_them_and_the_wrapup_reads_them_from_its_run_only(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "desk-out.tar")
            with tarfile.open(path, "w") as tar:
                for name, text in ((desk.LIVE_FILE, json.dumps({"schema": 1, "items": HEARD, "passes": {}})), ("desk.json", "{}")):
                    data = text.encode()
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            gh = FakeGitHub()
            env = {"GH_TOKEN": "x", "CALL_ISSUE": "40", "CALL_DATE": "2026-11-27", "DESK_RESULT_TAR": path, "GITHUB_RUN_ID": str(tc.DESK_RUN),
                   "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": "acme/control"}
            with mock.patch.dict(os.environ, env), mock.patch.object(desk_finish.runtime, "github_from_env", return_value=gh), \
                    mock.patch.object(desk_finish.config, "load", return_value=fx.cfg()), mock.patch.object(desk_finish.runtime, "summary"):
                self.assertEqual(desk_finish.main(), 0)
        bodies = [e[3] for e in gh.did("comment") if e[2] == 40]
        [entry] = desk.live_entries([{"user": {"login": ACTIONS_BOT}, "body": b} for b in bodies])
        self.assertEqual(len(entry["items"]), 4)
        # Read back by the wrap-up: from the desk's own run only.
        page = FakeGitHub()
        tc.call_page(page, date="2026-11-27")
        page.comment_map[("control", 40)] = [dict(fx.comment(b, user=ACTIONS_BOT, at=tc.iso(tc.NOW)), html_url="https://github.com/acme/control/issues/40#c2")
                                             for b in bodies]
        self.assertEqual(len(meetingread.live_from_desk(page, fx.cfg(), "2026-11-27")), 4)
        self.assertEqual(meetingread.live_from_desk(page, fx.cfg(), "2026-11-26"), [], "another day's call")
        forged = FakeGitHub()
        tc.call_page(forged, date="2026-11-27")
        forged.comment_map[("control", 40)] = [fx.comment(desk.live_comment("2026-11-27", tc.OTHER_RUN, 1, desk.live_items({"items": HEARD})),
                                                          user=ACTIONS_BOT, at=tc.iso(tc.NOW))]
        self.assertEqual(meetingread.live_from_desk(forged, fx.cfg(), "2026-11-27"), [], "a line from another workflow's run counts for nothing")


class TheReconciliation(unittest.TestCase):
    def setUp(self):
        self.built = wrapup.build(tw.answer(tw.PART_1, tw.PART_2), tw.RECORD_TEXT, {"ABC-3"})
        self.before = {i["line"] for i in self.built["uncaptured"]}
        wrapup.reconcile(self.built, desk.live_items({"items": HEARD}), tw.RECORD_TEXT)

    def at(self, line):
        return [i for i in self.built["items"] if line in i["lines"]]

    def test_a_match_keeps_its_ticket_and_is_never_filed_twice(self):
        self.assertIn(408, self.before)
        [found] = [i for i in self.at(408) if i["type"] == "automation"]
        self.assertEqual(found["live"], {"identity": f"live/{RUN}.1/1", "state": "started", "ref": "app#77"})
        self.assertNotIn(408, {i["line"] for i in self.built["uncaptured"]})
        entries = wrapup.tracker_entries(tw.RECORD, self.built, 20, company="Acme")
        self.assertNotIn(408, {e["line"] for e in entries})

    def test_what_the_reading_missed_is_found_at_the_records_line_and_filed(self):
        [found] = self.at(414)
        self.assertEqual((found["type"], found["live"]["identity"]), ("action", f"live/{RUN}.1/2"))
        entries = wrapup.tracker_entries(tw.RECORD, self.built, 20, company="Acme")
        self.assertIn(414, {e["line"] for e in entries}, "keyed meeting/2026-11-29/L0414, as any of the call's asks")

    def test_what_the_record_lacks_is_never_filed_and_taken_back_is_left_out(self):
        self.assertEqual([h["identity"] for h in self.built["heard_unverified"]], [f"live/{RUN}.1/3"])
        self.assertFalse(any("billing" in i["quote"] for i in self.built["items"]))
        self.assertFalse(any(i.get("live", {}).get("identity") == f"live/{RUN}.1/4" for i in self.built["items"]))
        digest = wrapup.render(tw.RECORD, self.built, [])
        self.assertIn("## Heard in the call, not in the record", digest)
        self.assertIn(f"heard live as live/{RUN}.1/3", digest)
        self.assertIn("stop it from its card if it was misheard", digest)
        self.assertIn("(heard live in the call; handed over then: app#77)", digest)

    def test_carried_forward_as_proposed_with_where_it_went(self):
        carried = {c["lines"][0]: c for c in wrapup.carry(tw.RECORD, self.built, [])}
        self.assertTrue(carried[408]["proposed"])
        self.assertEqual(carried[408]["live"], "app#77")
        parsed = wrapup.parse_block(wrapup.block("f" * 16, "2026-11-29", None, list(carried.values())))
        self.assertEqual(len(parsed["items"]), len(carried), "the block still reads with the new key")

    def test_nothing_heard_changes_nothing(self):
        plain = wrapup.build(tw.answer(tw.PART_1, tw.PART_2), tw.RECORD_TEXT, {"ABC-3"})
        again = wrapup.build(tw.answer(tw.PART_1, tw.PART_2), tw.RECORD_TEXT, {"ABC-3"})
        wrapup.reconcile(again, [], tw.RECORD_TEXT)
        self.assertEqual([i["line"] for i in again["uncaptured"]], [i["line"] for i in plain["uncaptured"]])


if __name__ == "__main__":
    unittest.main()
