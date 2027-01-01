"""The tracker's new-item cap (broker.py CreateBudget, `/v1/plane/known`) and
the shift doctor's `create_cap`. 2026-12-17: 40 a day, in memory (seven broker
restarts each gave it back whole), refused all afternoon, and nothing said so;
and the tick sent about 2,200 updates a tick that Plane had already."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "broker"))

import broker  # noqa: E402
import status  # noqa: E402
import test_triage as tt  # noqa: E402
import tickets_tick  # noqa: E402
from agentlib import config, doctor, planner, schedules, trackeritems, trackers  # noqa: E402

NOW = 1797_500_000.0


class Budget(unittest.TestCase):
    def test_a_cap_holds_back_and_says_whose(self):
        budget = broker.CreateBudget(limit=120, clock=lambda: NOW)
        self.assertEqual(budget.take("bromigos", 130), 120)
        budget.refused("bromigos", ["unstick/app/1/follow"] * 7 + ["finding/abc/20261217"] * 2 + ["lead/9b2e"] + ["../x"])
        seen = budget.observed("bromigos")
        self.assertEqual((seen["limit"], seen["created"], seen["refused"]), (120, 120, 11))
        self.assertEqual(seen["by_kind"], {"unstick": 7, "finding": 2, "lead": 1, "other": 1})

    def test_a_restart_keeps_the_day(self):
        first = broker.CreateBudget(limit=120, clock=lambda: NOW)
        first.take("bromigos", 100)
        first.refused("bromigos", ["finding/a/1"])
        kept = json.loads(json.dumps(first.snapshot(NOW)))
        self.assertNotIn("finding/a/1", json.dumps(kept), "never a key")
        again = broker.CreateBudget(limit=120, clock=lambda: NOW + 60)
        self.assertEqual(again.restore(kept, NOW + 60), 100)
        self.assertEqual(again.take("bromigos", 50), 20, "the day's 100 still count")
        self.assertEqual(again.observed("bromigos")["by_kind"], {"finding": 1})
        later = broker.CreateBudget(limit=120, clock=lambda: NOW + 2 * 86400)
        later.restore(kept, NOW + 2 * 86400)
        self.assertEqual(later.take("bromigos", 120), 120, "a day later it is whole again")
        with self.assertRaises(ValueError):
            broker.CreateBudget().restore({"times": {"Not A Name!": [NOW]}}, NOW)


class Unusual(unittest.TestCase):
    def test_a_day_without_a_cap_is_said_when_it_is_unusual(self):
        def found(created, limit=None, refused=0):
            return doctor.check_create_cap({"taken_at": "2026-12-18T20:00:00Z", "control_repo": "agents"},
                                           {"create_cap": {"schema": 1, "limit": limit, "created": created, "refused": refused, "by_kind": {}}})
        self.assertEqual(found(341), [])
        (one,) = found(doctor.CREATES_UNUSUAL)
        self.assertIn("Nothing was held back", one.summary)
        self.assertEqual(found(700, limit=500), [], "a cap that refused nothing")


class Known(unittest.TestCase):
    def test_the_hash_is_the_same_on_both_sides(self):
        self.assertEqual(broker.known_hash("ref:ticket 12", "closed/app/7"), tickets_tick._known_hash("ref:ticket 12", "closed/app/7"))
        self.assertEqual(broker.parse_known_request(json.dumps({"hashes": ["a" * 32]}).encode()), ["a" * 32])
        for bad in ({"hashes": ["x"]}, {"hashes": ["a" * 32], "more": 1}, {"hashes": ["a" * 32] * (broker.MAX_KNOWN_ASKED + 1)}, []):
            self.assertIsNone(broker.parse_known_request(json.dumps(bad).encode()))

    def test_the_memory_of_what_plane_has_outlives_a_restart(self):
        desk = broker.PlaneDesk({}, clock=lambda: NOW)
        desk._remember("bromigos", "11111111-2222-3333-4444-555555555555", "closed/app/7", asked="ref:ticket 12")
        kept = json.loads(json.dumps(broker.DeliveredRecord(desk).snapshot(NOW)))
        fresh = broker.PlaneDesk({}, clock=lambda: NOW + 60)
        self.assertEqual(broker.DeliveredRecord(fresh).restore(kept, NOW + 60), 2)
        self.assertTrue(fresh.delivered("bromigos", "ref:ticket 12", "closed/app/7"))

    def test_the_memory_of_the_items_made_outlives_a_restart(self):
        project, made = "11111111-2222-3333-4444-555555555555", "66666666-7777-8888-9999-000000000000"
        desk = broker.PlaneDesk({}, clock=lambda: NOW)
        desk._made_remember("bromigos", project, "security/0a1b", made, 7)
        desk._made_remember("bromigos", project, "finding/0a1b/1", made, None)
        kept = json.loads(json.dumps(broker.MadeRecord(desk).snapshot(NOW)))
        fresh = broker.PlaneDesk({}, clock=lambda: NOW + 60)
        self.assertEqual(broker.MadeRecord(fresh).restore(kept, NOW + 60), 2)
        self.assertEqual(fresh._made_known("bromigos", project, "security/0a1b"), {"id": made, "sequence_id": 7})
        self.assertIsNone(fresh._made_known("other", project, "security/0a1b"))
        week = NOW + broker.PLANE_DELIVERED_SECONDS
        self.assertEqual(broker.MadeRecord(broker.PlaneDesk({}, clock=lambda: week)).restore(kept, week), 0, "seven days, as in memory")
        good = [project, "security/0a1b", made, 7, NOW]
        for at, bad in ((0, "../x"), (1, "../x"), (2, "x"), (3, True), (3, "7"), (4, NOW + 999), (4, "now")):
            row = [bad if n == at else v for n, v in enumerate(good)]
            self.assertEqual(broker.MadeRecord(broker.PlaneDesk({})).restore({"bromigos": [row, good[:4]]}, NOW + 1), 0, row)
        with self.assertRaises(ValueError):
            broker.MadeRecord(broker.PlaneDesk({})).restore({"Not A Name!": []}, NOW)

    def test_the_tick_sends_only_what_plane_does_not_have(self):
        updates = [{"project": "BROMI", "item": "ref:ticket 12", "key": f"closed/app/{n}", "text": "x", "links": [], "state": ""} for n in range(70)]
        updates.append({"project": "BROMI", "item": "ref:ticket 13", "key": "choice/abc/accept", "text": "x", "links": [], "state": "", "intake": "accept"})
        known = {tickets_tick._known_hash(u["item"], u["key"]) for u in updates}
        sent = []

        def call(broker_url, path, body, most):
            if path == "/v1/plane/known":
                return 200, {"known": [h for h in json.loads(body)["hashes"] if h in known]}
            sent.extend(u["key"] for u in json.loads(body)["updates"])
            return 200, {"results": []}

        with tempfile.TemporaryDirectory() as directory:
            plan = os.path.join(directory, "plan.json")
            updates[3]["key"] = "closed/app/new"
            known.discard(tickets_tick._known_hash("ref:ticket 12", "closed/app/new"))
            with open(plan, "w") as handle:
                json.dump({"plane_updates": updates}, handle)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()), mock.patch.object(tickets_tick, "_keep_choice_results", lambda *a: None):
                tickets_tick.report(trackers.PLANE, plan, os.path.join(directory, "r.json"))
        self.assertEqual(sorted(sent), ["choice/abc/accept", "closed/app/new"], "a person's accept always goes")

    def test_an_older_broker_gets_everything_as_before(self):
        sent = []

        def call(broker_url, path, body, most):
            if path == "/v1/plane/known":
                return 404, {}
            sent.extend(json.loads(body)["updates"])
            return 200, {"results": []}

        with tempfile.TemporaryDirectory() as directory:
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump({"plane_updates": [{"project": "BROMI", "item": "ref:ticket 12", "key": f"closed/app/{n}", "text": "x", "links": [], "state": ""} for n in range(65)]}, handle)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()), mock.patch.object(tickets_tick, "_keep_choice_results", lambda *a: None):
                tickets_tick.report(trackers.PLANE, plan, os.path.join(directory, "r.json"))
        self.assertEqual(len(sent), 65)


class Doctor(unittest.TestCase):
    def test_a_day_with_refusals_is_one_ticket_saying_whose(self):
        lab = {"create_cap": {"schema": 1, "limit": 120, "created": 120, "refused": 31, "first_refused_at": "2026-12-17T19:00:00Z",
                              "last_refused_at": "2026-12-17T21:00:00Z", "by_kind": {"unstick": 20, "finding": 10, "lead": 1}}}
        (found,) = doctor.check_create_cap({"taken_at": "2026-12-17T21:30:00Z", "control_repo": "agents"}, lab)
        self.assertEqual((found.key, found.severity, found.lane), ("create_cap:2026-12-17", "slow", "coordinator"))
        self.assertIn("refused 31 item(s)", found.summary)
        self.assertIn("20 the lead's follow-ups on stopped work, 10 the doctors' findings, 1 the lead's and the founders' proposals", found.summary)
        self.assertEqual(doctor.check_create_cap({"taken_at": "x"}, {"create_cap": dict(lab["create_cap"], refused=0)}), [])
        self.assertEqual(doctor.check_create_cap({}, None), [])

    def test_it_is_registered(self):
        self.assertIn("create_cap", dict(doctor.CHECKS))
        self.assertIn("create_cap", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("create_cap", schedules.DOCTOR_CHECKS)


class NeverGivenUp(unittest.TestCase):
    """2026-12-18: 341 items were written down in a day against a cap of 120, and the tick sent each for 48 hours only."""

    KEY = "unstick/app/7"

    def test_only_what_the_cap_refused_and_is_a_day_old_is_marked(self):
        results = [{"key": self.KEY, "result": "refused", "why": "daily_cap"}, {"key": "finding/a/1", "result": "refused", "why": "bad_label"},
                   {"key": "lead/x", "result": "refused", "why": "daily_cap"}, {"key": "ghost/1", "result": "created"}]
        self.assertEqual(trackeritems.capped(results, [self.KEY, "finding/a/1", "ghost/1"]), [self.KEY], "lead/x is not a day old yet")

    def test_the_line_round_trips_and_a_forged_one_does_not(self):
        body = trackeritems.waiting_comment([self.KEY], fx.TICK_RUN)
        (mark,) = trackeritems.waiting_marks([fx.comment(body, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual((mark["keys"], mark["run"]), ([self.KEY], fx.TICK_RUN))
        self.assertEqual(trackeritems.waiting_marks([fx.comment(body, user="someone")], fx.ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            trackeritems.waiting_comment(["../x"], 1)

    def test_a_marked_item_is_sent_for_as_long_as_the_cap_refuses_it(self):
        made = trackeritems.item(self.KEY, "T", "Narrower", "text")

        def sent(line_hours, *mark_hours, run=fx.TICK_RUN):
            gh = fx.FakeGitHub()
            comments = [fx.comment(trackeritems.comment("plane", "lead:unstick", fx.TICK_RUN, made, "x"), user=fx.ACTIONS_BOT, at=fx.ago(hours=line_hours))]
            comments += [fx.comment(trackeritems.waiting_comment([self.KEY], run), user=fx.ACTIONS_BOT, at=fx.ago(hours=h)) for h in mark_hours]
            gh.state_issue("Tracker", 11, comments)
            p = planner.build_plan(config.parse(tt.BUSINESS), gh, fx.NOW, 2, (), plane=tt.BROKER)
            return [e.get("mark", False) for e in p["tracker_resend"]]
        self.assertEqual(sent(10), [False])
        self.assertEqual(sent(30), [True], "a day old: written down if the cap refuses it again")
        self.assertEqual(sent(60), [], "made or refused for another reason: as before")
        self.assertEqual(sent(60, 20), [False], "still waiting: sent on")
        self.assertEqual(sent(71, 60, 30), [True], "three days later too, marked again once a day")
        self.assertEqual(sent(71, 60), [], "no mark since: it was made")
        self.assertEqual(sent(60, 20, run=999), [], "a mark no tick wrote counts for nothing")

    def test_the_step_writes_one_line(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "plan.json"), "w") as handle:
                json.dump({"tracker_resend": [{"kind": "plane", "item": {"key": self.KEY}, "mark": True}]}, handle)
            for why, wrote in (("daily_cap", 1), ("bad_label", 0)):
                with open(os.path.join(folder, "tracker-results.json"), "w") as handle:
                    json.dump({"results": [{"key": self.KEY, "result": "refused", "why": why}]}, handle)
                control = mock.Mock(_ledger_counts={})
                control.comment = mock.Mock(return_value={"id": 1})
                with mock.patch.object(status.config, "load", return_value=fx.cfg()), mock.patch.object(status.runtime, "github_from_env", return_value=control), \
                        mock.patch.object(status.ledgerwrite, "issue", return_value={"number": 11, "comments": 0}), mock.patch.object(status.runtime, "run_id", return_value=5):
                    status.capped_items(os.path.join(folder, "plan.json"))
                self.assertEqual(control.comment.call_count, wrote, why)


if __name__ == "__main__":
    unittest.main()
