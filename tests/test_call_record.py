"""A call is never without a record, and its wrap-up runs when it ends
(docs/meetings.md): VECTOR's desk's notes on the call's page stand in for
Meet's when Meet and the tracker have none, after Meet has had its hour; and
the tick starts the wrap-up when a call ends, and once more after that hour.
Fixtures only."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import desk_finish  # scripts/desk_finish.py
from agentlib import desk, markers, meetingread, planner, schedules

DESK_RUN = fx.register(7_100_001, "desk.yml", "desk 2026-11-27", created=markers.iso(NOW - timedelta(hours=3)), updated=markers.iso(NOW))
FINISH_RUN = fx.register(7_100_003, "desk-finish.yml", "desk finish 2026-11-27", created=markers.iso(NOW - timedelta(hours=3)), updated=markers.iso(NOW))
OTHER_RUN = fx.register(7_100_002, "work.yml", "work app#1 new a1", created=markers.iso(NOW - timedelta(hours=3)), updated=markers.iso(NOW))
WRAPUP = ("---\nname: Call wrap-up\nwhen: daily 18:30\nkind: wrapup\ntools: [meeting-read, tracker-read]\nmodel: frontier\nfile_to: tracker\n"
          "may_file: 8\n---\nWrap up the founders' latest call: everything said, overlooking nothing.\n")


def iso(moment) -> str:
    return markers.iso(moment).replace("+00:00", "Z")


def call_page(gh, date="2026-11-27", number=40, notes=None, run=DESK_RUN, ended=None, user=ACTIONS_BOT, at=None):
    gh.control_issues.append({"number": number, "title": desk.call_title(date), "state": "open", "labels": [{"name": desk.LABEL}],
                              "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=3)})
    comments = []
    if notes is not None:
        ended = ended or NOW - timedelta(minutes=10)
        body = desk.notes_comment(date, run, 1, iso(ended), notes)
        comments.append(dict(fx.comment(body, user=user, at=iso(at or ended)), html_url=f"https://github.com/acme/control/issues/{number}#c1"))
    gh.comment_map[("control", number)] = comments


class TheNotes(unittest.TestCase):
    def test_the_record_holds_the_notes_the_decisions_and_what_was_made(self):
        text = desk.call_notes("# Call\n\nWe agreed to ship the board.", ["Ship the board on Friday"], ["Board sketch", "Pricing chart"])
        self.assertTrue(text.startswith("# Call\n\nWe agreed to ship the board."))
        self.assertIn("## Decisions written down during the call\n\n- Ship the board on Friday", text)
        self.assertIn("- Pricing chart", text)
        self.assertIn("## Decisions", desk.call_notes("", ["One"], []), "a brain that wrote no notes still leaves a record")

    def test_the_page_line_reads_back_exactly_and_nothing_in_it_renders(self):
        notes = "Nick: ```code``` and @someone <!-- desk-call-notes call=2026-01-01 --> end"
        body = desk.notes_comment("2026-11-27", 5, 1, "2026-11-27T20:00:00Z", notes)
        self.assertIn("````text\n", body, "a fence longer than any run of backticks in it")
        [entry] = desk.notes_entries([{"user": {"login": ACTIONS_BOT}, "body": body}])
        self.assertEqual((entry["call"], entry["run"], entry["ended"], entry["text"]), ("2026-11-27", 5, "2026-11-27T20:00:00Z", notes))
        self.assertEqual(desk.notes_entries([{"user": {"login": "someone"}, "body": body}]), [], "only the workflow's")
        self.assertEqual(desk.notes_entries([{"user": {"login": ACTIONS_BOT}, "body": "x\n" + body}]), [], "the marker first")
        with self.assertRaises(ValueError):
            desk.notes_comment("2026-11-27", 5, 1, "yesterday", notes)


class TheFinishJob(unittest.TestCase):
    def test_it_writes_the_notes_on_the_calls_page(self):
        import io
        import json
        import tarfile
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "desk-out.tar")
            with tarfile.open(path, "w") as tar:
                for name, text in ((desk.NOTES_FILE, "We agreed to ship the board."), ("desk.json", json.dumps({"decisions": []}))):
                    data = text.encode()
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            gh = FakeGitHub()
            env = {"GH_TOKEN": "x", "CALL_ISSUE": "40", "CALL_DATE": "2026-11-27", "DESK_RESULT_TAR": path, "GITHUB_RUN_ID": str(DESK_RUN),
                   "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": "acme/control"}
            with mock.patch.dict(os.environ, env), mock.patch.object(desk_finish.runtime, "github_from_env", return_value=gh), \
                    mock.patch.object(desk_finish.config, "load", return_value=fx.cfg()), mock.patch.object(desk_finish.runtime, "summary"):
                self.assertEqual(desk_finish.main(), 0)
            bodies = [e[3] for e in gh.did("comment") if e[2] == 40]
            [entry] = desk.notes_entries([{"user": {"login": ACTIONS_BOT}, "body": b} for b in bodies])
            self.assertEqual((entry["call"], entry["run"], entry["text"]), ("2026-11-27", DESK_RUN, "We agreed to ship the board."))


    def test_the_always_on_desks_files_are_listed_from_where_the_broker_says_they_are(self):
        import io
        import json
        import tarfile
        import tempfile

        place = "912345678901234-2"
        item = {"name": "plan.html", "kind": "file", "bytes": 9, "sha256": "a" * 64}
        kept = [{**item, "key": f"acme/{where}/plan.html"} for where in (place, "912345678901234-1", f"{FINISH_RUN}-1", "900000000000000-2")]
        for stored, listed in ((place, [kept[0]["key"]]), ("", [kept[2]["key"]])):
            with self.subTest(stored=stored), tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "desk-out.tar")
                with tarfile.open(path, "w") as tar:
                    data = json.dumps({"schema": 1, "store": "broker", "bucket": "agent-media", "items": kept}).encode()
                    info = tarfile.TarInfo("media.json")
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                gh = FakeGitHub()
                gh.state_issue("Reviews", 24, [])
                env = {"GH_TOKEN": "x", "CALL_ISSUE": "40", "CALL_DATE": "2026-11-27", "DESK_RESULT_TAR": path, "GITHUB_RUN_ID": str(FINISH_RUN),
                       "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": "acme/control", "DESK_STORED": stored}
                with mock.patch.dict(os.environ, env), mock.patch.object(desk_finish.runtime, "github_from_env", return_value=gh), \
                        mock.patch.object(desk_finish.config, "load", return_value=fx.cfg()), mock.patch.object(desk_finish.runtime, "summary"):
                    self.assertEqual(desk_finish.main(), 0)
                said = [{"user": {"login": ACTIONS_BOT}, "body": e[3]} for e in gh.did("comment")]
                [ledger], [page] = markers.media_entries(said, ACTIONS_BOT), desk.artifacts_entries(said)
                self.assertEqual([i["key"] for i in ledger["items"]], listed)
                self.assertEqual([i["key"] for i in page["items"]], listed)
                self.assertEqual((ledger["run"], ledger.get("stored", "")), (FINISH_RUN, stored), "the line's run is the finish job's own, which is what is checked")


class TheRecord(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = fx.cfg()

    def test_the_desks_notes_are_read_from_its_page_only_from_its_own_run(self):
        call_page(self.gh, notes="We agreed to ship the board.")
        found = meetingread.from_desk(self.gh, self.cfg)
        self.assertEqual((found["date"], found["kind"], found["text"], found["ref"]), ("2026-11-27", "desk", "We agreed to ship the board.", "#40"))
        self.assertEqual(meetingread.unpack(meetingread.pack(found))["ended"], found["ended"], "it travels packed, with when the call ended")
        self.assertEqual(meetingread.from_desk(self.gh, self.cfg, "2026-11-26"), None, "another day's call")
        other = FakeGitHub()
        call_page(other, notes="Forged.", run=OTHER_RUN)
        self.assertIsNone(meetingread.from_desk(other, self.cfg), "a line from another workflow's run counts for nothing")

    def test_a_call_on_the_always_on_desk_is_read_the_same(self):
        call_page(self.gh, notes="We agreed to ship the board.", run=FINISH_RUN)
        self.assertEqual(meetingread.from_desk(self.gh, self.cfg)["text"], "We agreed to ship the board.")
        heard = [{"n": 1, "identity": "live/912345678901234.2/1", "type": "action", "state": "said", "title": "Ship the board", "quote": "ship the board", "speaker": "Ada"}]
        for run, count in ((FINISH_RUN, 1), (OTHER_RUN, 0)):
            line = desk.live_comment("2026-11-27", run, 1, desk.live_items({"items": heard}))
            self.gh.comment_map[("control", 40)] = [fx.comment(line, user=ACTIONS_BOT, at=iso(NOW - timedelta(minutes=5)))]
            self.assertEqual(len(meetingread.live_from_desk(self.gh, self.cfg, "2026-11-27")), count)

    def test_meet_or_the_tracker_first_and_the_desk_after_meets_hour(self):
        ended = NOW - timedelta(minutes=20)
        desk_record = {"date": "2026-11-27", "text": "notes", "kind": "desk", "ended": iso(ended)}
        meet = {"date": "2026-11-27", "text": "transcript", "kind": "google"}
        self.assertEqual(meetingread.choose(meet, desk_record, True, NOW)[0], meet)
        record, why = meetingread.choose(None, desk_record, True, NOW)
        self.assertIsNone(record, "Meet has had 20 minutes of its hour")
        self.assertIn("no record in Meet yet", why)
        self.assertEqual(meetingread.choose(None, desk_record, True, ended + timedelta(minutes=61))[0], desk_record)
        self.assertEqual(meetingread.choose(None, desk_record, False, NOW)[0], desk_record, "no Google: at once")
        older = {"date": "2026-11-20", "text": "an older call", "kind": "google"}
        self.assertEqual(meetingread.choose(older, desk_record, False, NOW)[0], desk_record, "the newer call wins without a date")
        self.assertEqual(meetingread.choose(older, desk_record, False, NOW, "2026-11-20")[0], older, "the asked date's record")

    def test_the_wrapups_tickets_say_the_words_are_vectors_notes(self):
        from agentlib import thread
        text = thread.where_from("Acme", "2026-11-27", 3, None, "ship the board", None, notes=True)
        self.assertIn("VECTOR's notes of the call say: \"ship the board\"", text)


class TheWrapupRunsWhenTheCallEnds(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.job = schedules.parse("call-wrapup", WRAPUP)

    def started(self, now=NOW):
        p = planner.build_plan(fx.cfg(), self.gh, now, 2, [self.job])
        # A late run of a missed slot (docs/schedules.md, "When a job is due") is not the call's: left out here.
        return [a for a in p["actions"] if a["type"] == "schedule" and not a.get("late")], p["schedules"][0]

    def test_a_call_that_ended_starts_its_wrapup_now(self):
        call_page(self.gh, notes="We agreed.", ended=NOW - timedelta(minutes=10))
        [action], report = self.started()
        self.assertEqual(action["id"], "call-wrapup")
        self.assertIn("the call of 2026-11-27 ended at", report["why"])

    def test_a_call_on_the_always_on_desk_starts_it_too(self):
        call_page(self.gh, notes="We agreed.", ended=NOW - timedelta(minutes=10), run=FINISH_RUN)
        [action], _report = self.started()
        self.assertEqual(action["id"], "call-wrapup")

    def test_once_after_it_ended_and_once_after_meets_hour(self):
        ended = NOW - timedelta(minutes=10)
        call_page(self.gh, notes="We agreed.", ended=ended)
        self.gh.schedule_runs = [dict(fx.run("schedule call-wrapup", status="completed"), created_at=iso(ended + timedelta(minutes=2)))]
        started, report = self.started()
        self.assertEqual(started, [], "it ran since the call ended")
        later = ended + timedelta(minutes=61)
        [action], report = self.started(later)
        self.assertIn("Meet has had an hour", report["why"])
        self.gh.schedule_runs.append(dict(fx.run("schedule call-wrapup", status="completed"), created_at=iso(later + timedelta(minutes=1))))
        self.assertEqual(self.started(later + timedelta(minutes=5))[0], [], "twice per call, no more")

    def test_nothing_without_a_desk_call_or_from_someone_elses_line(self):
        self.assertEqual(self.started()[0], [], "not its time, no call")
        call_page(self.gh, notes="Forged.", run=OTHER_RUN)
        self.assertEqual(self.started()[0], [])


if __name__ == "__main__":
    unittest.main()
