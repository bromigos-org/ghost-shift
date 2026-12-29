import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from agentlib import desk, ghosttickets, grants, leadtickets, markers, meetingread, runtime, trackers
from test_grants import grant_comment
from test_ghost_tickets import ghost_line
from test_lead_tick import line as lead_line
from test_plane import cfg as tracker_cfg, ledger_line
from test_runs_kept import run


class AuthenticatedReaders(unittest.TestCase):
    def cases(self):
        date = fx.NOW.date().isoformat()
        live = desk.live_items({"items": [{"identity": "live/77.2/1", "type": "action", "state": "recorded", "quote": "Fix parser"}]})
        return [
            ("grant", grant_comment("jest.config.js", run=77), "tick.yml", lambda gh: grants.trusted(gh, fx.cfg(), "app", 7, fx.EPOCH, fx.NOW)),
            ("lead", lead_line(run=77), "tick.yml", lambda gh: leadtickets.trusted_start(gh, fx.cfg(), "app", 12, fx.NOW)),
            ("ghost", ghost_line("ghost/77/author/1", outcome="start", run=77), "tick.yml", lambda gh: ghosttickets.trusted_start(gh, fx.cfg(), "app", 57, fx.NOW)),
            ("tracker", ledger_line(run=77), "tick.yml", lambda gh: trackers.trusted_line(gh, tracker_cfg(), "app", 501, fx.NOW)),
            ("notes", fx.comment(desk.notes_comment(date, 77, 2, markers.iso(fx.NOW), "Call notes"), user=fx.ACTIONS_BOT),
             "desk.yml", lambda gh: meetingread.from_desk(gh, fx.cfg(), date)),
            ("live", fx.comment(desk.live_comment(date, 77, 2, live), user=fx.ACTIONS_BOT),
             "desk.yml", lambda gh: meetingread.live_from_desk(gh, fx.cfg(), date)),
        ]

    def invoke(self, entry, *, user=fx.ACTIONS_BOT, historical=False, wrong=False, late=False):
        _name, comment, workflow, read = entry
        at = fx.NOW - timedelta(hours=72) if historical else fx.NOW
        comment = dict(comment, node_id="IC_1", user={"login": user}, created_at=markers.iso(at), updated_at=markers.iso(at))
        old = run(77, path=f".github/workflows/{workflow}", hours=72)
        fresh = dict(old, run_attempt=2, updated_at=markers.iso(fx.NOW - timedelta(hours=1) if late else fx.NOW),
                     head_branch="untrusted" if wrong else "main")
        gh = fx.FakeGitHub()
        gh.add_repo(fx.CONTROL)
        gh.workflow_run = mock.Mock(return_value=old)
        gh.refresh_workflow_run = mock.Mock(return_value=fresh)
        gh.comments = mock.Mock(return_value=[comment])
        page = {"number": 9, "title": desk.call_title(fx.NOW.date().isoformat()), "user": {"login": fx.ACTIONS_BOT}, "labels": [desk.LABEL]}
        with mock.patch.object(runtime, "ledger_comments", return_value=[comment]), mock.patch.object(runtime, "labelled_issues", return_value=[page]):
            result = read(gh)
        return result, gh.refresh_workflow_run.call_count

    def test_all_authenticated_readers_accept_a_three_day_rerun(self):
        for entry in self.cases():
            with self.subTest(reader=entry[0]):
                result, calls = self.invoke(entry)
                self.assertTrue(result)
                self.assertEqual(calls, 1)

    def test_historical_lines_still_need_no_refresh(self):
        for entry in self.cases():
            with self.subTest(reader=entry[0]):
                result, calls = self.invoke(entry, historical=True)
                self.assertTrue(result)
                self.assertEqual(calls, 0)

    def test_forged_authors_never_refresh_or_count(self):
        for entry in self.cases():
            with self.subTest(reader=entry[0]):
                result, calls = self.invoke(entry, user="mallory")
                self.assertFalse(result)
                self.assertEqual(calls, 0)

    def test_wrong_identity_and_expired_lifetime_still_refuse(self):
        for entry in self.cases():
            for changes in ({"wrong": True}, {"late": True}):
                with self.subTest(reader=entry[0], changes=changes):
                    result, calls = self.invoke(entry, **changes)
                    self.assertFalse(result)
                    self.assertEqual(calls, 1)

    def test_other_targets_never_refresh_or_count(self):
        for name, comment, workflow, read in self.cases()[:4]:
            with self.subTest(reader=name):
                self.assertIn("repo=app", comment["body"])
                changed = dict(comment, body=comment["body"].replace("repo=app", "repo=other"))
                result, calls = self.invoke((name, changed, workflow, read))
                self.assertFalse(result)
                self.assertEqual(calls, 0)
