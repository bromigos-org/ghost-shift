"""The clock of a tick on the lab's forge (tickclock.py; docs/events.md, "The forge's clock"): it starts the tick when the
bell rang or it is time, never beside one that waits, and a tick that stays away is started once and then said aloud.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_tick_switch as switch  # noqa: E402
import tickclock  # noqa: E402
import tickkeeper  # noqa: E402
import ticks  # noqa: E402
import webhook  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions"))
import keeping  # noqa: E402

API = "http://forgejo-http.forgejo-example.svc.cluster.local:3000"
MINUTE = 60


class ClockCase(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.meanwhile, self.kinds, self.issues = None, [], []
        self.runs, self.asked, self.lines, self.notices, self.answer, self.store_away = [], [], [], [], 204, False
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        os.mkdir(os.path.join(folder.name, "example"))
        for name, value in (("username", "example-engine"), ("password", "Throwaway-pass-1x")):
            with open(os.path.join(folder.name, "example", name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.folder = folder.name
        self.doors = ticks.Doors(clock=lambda: self.now)
        self.doors.counting("example", "forge")
        self.wakes = webhook.Wakes(clock=lambda: self.now)
        self.wakes.wait = lambda business, seconds, listener: self.wakes._take(business, self.now, listener)[:2]
        tick = tickclock.Clocked(API, switch.REPO, switch.TICK, "main")
        self.clock = tickclock.TickClock("example", tick, self.folder, self.wakes, self.doors, self.http,
                                         lambda **line: self.lines.append(line), self.notice, clock=lambda: self.now)

    def notice(self, line, kind):
        self.kinds.append(kind)
        if self.store_away:
            return False
        self.notices.append(line)
        return True

    def http(self, method, url, headers, body, timeout):
        self.assertTrue(headers["Authorization"].startswith("Basic "))
        if "/issues?" in url:
            self.assertEqual((method, url), ("GET", f"{API}/api/v1/repos/{switch.REPO}/issues?state=all&type=issues&limit=10&labels=schedule%3Ashift-doctor"))
            return self.issues
        self.assertTrue(url.startswith(f"{API}/api/v1/repos/{switch.REPO}/actions/"), url)
        if method == "GET":
            if self.meanwhile:
                self.meanwhile()
            return 200, json.dumps({"workflow_runs": self.runs}).encode()
        self.assertEqual((url.rsplit("/actions/", 1)[1], json.loads(body)), ("workflows/tick.yml/dispatches", {"ref": "main"}))
        if self.answer == "away":
            raise OSError("away")
        self.asked.append(self.now)
        return self.answer, b""

    def run_for(self, minutes, ticking=True):
        """Half a minute a step; with `ticking`, each start is let in at once."""
        before = len(self.asked)
        for _ in range(int(minutes * 2)):
            self.now += 30
            had = len(self.asked)
            self.clock.step()
            if ticking and len(self.asked) > had:
                self.doors.let_in("example", "forge")
        return len(self.asked) - before

    def said(self, result):
        return [line for line in self.lines if line["result"] == result]


class Clock(ClockCase):
    def test_every_ten_minutes_and_soon_after_the_broker_s_start(self):
        self.assertEqual(self.run_for(2), 1)
        self.assertEqual(self.run_for(60), 6)
        self.assertEqual(self.notices, [])

    def test_the_bell_starts_one_and_no_more_than_every_two_minutes(self):
        self.run_for(2)
        for _ in range(8):
            self.wakes.ring("example", "lead")
            self.run_for(0.5)
        self.assertEqual(len(self.asked), 3)
        self.assertEqual(self.said("started")[-1]["why"], "bell: lead")

    def test_a_bell_the_heartbeat_took_is_still_the_clock_s(self):
        self.wakes.ring("example", "plane")
        self.assertTrue(self.wakes.take("example", "heartbeat"))
        self.assertTrue(self.wakes.take("example", "clock"))

    def test_nothing_beside_a_run_that_waits(self):
        self.runs = [{"id": 2, "workflow_id": "tick.yml", "prettyref": "main", "status": "waiting"}, {"id": 1, "workflow_id": "tick.yml", "prettyref": "main", "status": "running"}]
        self.doors.let_in("example", "forge")
        self.wakes.ring("example", "lead")
        self.assertEqual(self.run_for(9), 0)

    def test_one_runs_and_only_a_bell_starts_another_behind_it(self):
        self.runs = [{"id": 7, "workflow_id": "other.yml", "status": "waiting"}, {"id": 1, "workflow_id": "tick.yml", "prettyref": "main", "status": "running"}]
        self.doors.let_in("example", "forge")
        self.assertEqual(self.run_for(9), 0)
        self.wakes.ring("example", "choice")
        self.assertEqual(self.run_for(1), 1)

    def test_a_bell_waits_out_a_forge_that_is_away(self):
        self.run_for(2)
        self.wakes.ring("example", "lead")
        self.answer = "away"
        self.assertEqual(self.run_for(5), 0)
        self.assertEqual(len(self.said("forge_away")), 1, "one line, not one a try")
        self.answer = 204
        self.assertEqual(self.run_for(1.5), 1)
        self.assertEqual(self.said("started")[-1]["why"], "bell: lead")


    def test_another_branch_s_run_is_none_of_its_business_and_an_older_one_that_waits_is(self):
        self.runs = [{"id": 9, "workflow_id": "tick.yml", "prettyref": "else", "status": "waiting"}]
        self.assertEqual(self.run_for(2), 1)
        self.runs = [{"id": 9, "workflow_id": "tick.yml", "prettyref": "main", "status": "success"}, {"id": 8, "workflow_id": "tick.yml", "prettyref": "main", "status": "waiting"}]
        self.assertEqual(self.run_for(12), 0)

    def test_a_start_that_took_two_tries_counts_from_the_one_that_was_taken(self):
        self.run_for(2)
        self.run_for(3)
        self.wakes.ring("example", "lead")
        self.answer = "away"
        self.run_for(1)
        self.answer = 204
        self.assertEqual(self.run_for(1), 1)
        self.wakes.ring("example", "plane")
        self.assertEqual(self.run_for(1), 0)
        self.assertEqual(self.run_for(1.5), 1)


    def test_ticks_that_come_and_fail_are_told_once_a_streak(self):
        def ended(*words):
            self.runs = [{"id": 90 - n, "workflow_id": "tick.yml", "prettyref": "main", "status": word} for n, word in enumerate(words)]
            self.run_for(12)
            return len(self.notices)
        self.assertEqual(ended("failure", "failure", "success", "failure"), 0)
        self.assertEqual(ended("failure", "cancelled", "failure", "failure", "success"), 1)
        self.assertEqual((self.notices[0], self.kinds), ("The ghosts' tick came and failed 3 times in a row on our forge, so no new work starts. The newest is run 90.", ["tick_failing"]))
        self.assertEqual(ended("failure", "failure", "failure", "failure", "success"), 1)
        self.assertEqual(ended("success", "failure", "failure", "failure"), 1)
        self.assertEqual(ended("failure", "failure", "failure", "success"), 2)
        self.assertIn(tickclock.FAILING_KIND, keeping.NOTICE_KINDS)

    def test_the_newest_digest_on_the_forge(self):
        def issue(number, at, *labels):
            return {"number": number, "created_at": at, "labels": [{"name": name} for name in labels]}
        for answer, found in (((200, json.dumps([issue(100003, "2026-12-26T10:00:00Z", "schedule:shift-doctor"), issue(100002, "2026-12-26T09:00:00-08:00", "digest", "schedule:shift-doctor"),
                                                 issue(100001, "2026-12-26T08:00:00Z", "digest", "schedule:shift-doctor")]).encode()), (100002, 1798304400.0)),
                              ((200, b"[]"), (None, None)), ((404, b"{}"), None), ((200, b"{}"), None)):
            self.issues = answer
            self.assertEqual(self.clock.digest("shift-doctor"), found)


class Dead(ClockCase):
    def test_a_store_that_is_away_gets_the_line_later(self):
        self.store_away = True
        self.run_for(60, ticking=False)
        self.assertEqual(self.notices, [])
        self.store_away = False
        self.run_for(30, ticking=False)
        self.assertEqual(len(self.notices), 1)

    def test_a_refused_line_is_not_a_stored_one(self):
        for receipts, good in ((None, False), ([], False), ([{"status": "refused", "reason": "x"}], False), ([{"status": "appended"}], True), ([{"status": "duplicate"}], True), ([{"status": "conflict"}], True)):
            self.assertIs(tickclock.stored(receipts), good, receipts)

    def test_restarts_during_the_silence_hold_nothing_back_and_repeat_nothing(self):
        for _ in range(16):
            self.run_for(5, ticking=False)
            kept = json.loads(json.dumps(self.doors.snapshot(self.now)))
            self.doors = ticks.Doors(clock=lambda: self.now)
            self.doors.restore(kept, self.now)
            self.doors.counting("example", "forge")
            self.clock = tickclock.TickClock("example", self.clock.tick, self.folder, self.wakes, self.doors, self.http,
                                             lambda **line: self.lines.append(line), self.notice, clock=lambda: self.now)
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(sum(line["why"] == "none_came" for line in self.said("started")), 1)

    def test_a_tick_that_comes_while_the_forge_answers_ends_it(self):
        self.run_for(44, ticking=False)
        self.meanwhile = lambda: self.doors.let_in("example", "forge")
        self.run_for(20, ticking=False)
        self.assertEqual(self.notices, [])
        self.assertNotIn("none_came", [line["why"] for line in self.said("started")])

    def test_started_once_by_the_broker_itself_then_said_once(self):
        """Every start is taken and none ever arrives (no runner, say)."""
        self.run_for(44, ticking=False)
        self.assertEqual((self.said("started")[-1]["why"], self.notices), ("due", []))
        self.run_for(1, ticking=False)
        self.assertEqual(self.said("started")[-1]["why"], "none_came")
        self.run_for(9, ticking=False)
        self.assertEqual(self.notices, [])
        self.run_for(2, ticking=False)
        self.assertEqual(len(self.notices), 1)
        self.assertRegex(self.notices[0], r"^No tick ran for 5[5-6] minutes, so the ghosts stand still\. 10 minutes ago the broker started one itself, and none came\.$")
        self.run_for(300, ticking=False)
        self.assertEqual(len(self.notices), 1, "once a silence")
        self.assertEqual(sum(line["why"] == "none_came" for line in self.said("started")), 1)

    def test_a_run_that_hangs_in_the_queue_does_not_hold_the_rescue_back(self):
        self.runs = [{"id": 2, "workflow_id": "tick.yml", "prettyref": "main", "status": "waiting"}]
        self.assertEqual(self.run_for(44, ticking=False), 0)
        self.assertEqual(self.run_for(2, ticking=False), 1)
        self.run_for(11, ticking=False)
        self.assertEqual(len(self.notices), 1)

    def test_the_start_that_helps_is_the_end_of_it(self):
        self.run_for(44, ticking=False)
        self.run_for(30)
        self.assertEqual(self.notices, [])
        self.assertEqual(len(self.said("tick_came_back")), 1)
        self.run_for(56, ticking=False)
        self.assertEqual(len(self.notices), 1, "the next silence is its own")

    def test_a_forge_that_is_away_is_said_so(self):
        self.answer = "away"
        self.run_for(58, ticking=False)
        self.assertIn("the broker could not start one: the forge does not answer, and none came.", self.notices[0])

    def test_a_broker_without_an_account_on_the_forge_still_watches(self):
        self.clock.tick.url = ""
        self.run_for(30)
        self.assertEqual((self.asked, len(self.said("no_account"))), ([], 1))
        self.run_for(27, ticking=False)
        self.assertIn("the broker could not start one: it has no account there, and none came.", self.notices[0])

    def test_a_tick_somebody_switched_off_is_left_alone(self):
        skipped = {"id": 5, "workflow_id": "tick.yml", "prettyref": "main", "status": "skipped"}
        self.meanwhile = lambda: self.runs.__setitem__(slice(None), [{**skipped, "created": datetime.fromtimestamp(self.now - 400, timezone.utc).isoformat()}])
        self.run_for(200, ticking=False)
        self.assertEqual(self.notices, [])
        self.assertNotIn("none_came", [line["why"] for line in self.said("started")])

    def test_an_old_skipped_run_says_nothing_of_now(self):
        """Switched on again, and the starts make no run: a dead tick like any other."""
        for created in ("2026-01-01T00:00:00Z", "", None):
            self.setUp()
            self.runs = [{"id": 5, "workflow_id": "tick.yml", "prettyref": "main", "status": "skipped", "created": created}]
            self.run_for(58, ticking=False)
            self.assertEqual(len(self.notices), 1, created)

    def test_a_restart_of_the_broker_does_not_start_the_count_again(self):
        self.run_for(5)
        kept = json.loads(json.dumps(self.doors.snapshot(self.now)))
        last = self.doors.heard("example", "forge")
        self.now += 40 * MINUTE
        again = ticks.Doors(clock=lambda: self.now)
        self.assertEqual(again.restore(kept, self.now), 1)
        again.counting("example", "forge")
        self.assertEqual(again.heard("example", "forge"), last)
        again.counting("example", "github")
        again.counting("example", "forge")
        self.assertEqual(again.heard("example", "forge"), self.now, "a turned switch counts from its turn")
        for wrong in ({"in": [["example", "both", 1]]}, {"in": [[1, "forge", 1]]}, {"turned": [["example", "forge", True]]}, {"in": [["example", "forge", self.now + 9999]]}, {"tried": [["example", 5, "x", 1]]}):
            with self.assertRaises(ValueError):
                ticks.Doors().restore(wrong, self.now)

    def test_the_line_fits_the_notice_and_the_store_takes_its_kind(self):
        self.answer = "away"
        self.now += 100_000 * MINUTE
        self.run_for(12, ticking=False)
        self.assertLessEqual(len(self.notices[0]), 160)
        self.assertIn(tickclock.NOTICE_KIND, tickkeeper.NOTICE_KINDS)
        self.assertIn(tickclock.NOTICE_KIND, keeping.NOTICE_KINDS)
        event = tickkeeper.notice_event(self.notices[0], self.now, tickclock.NOTICE_KIND)
        self.assertEqual(event["payload"]["line"], self.notices[0])
        self.assertIsNotNone(keeping.NOTICE_KEY_RE.fullmatch(event["source"]["key"]))


class Who(switch.Ticks):
    def test_only_a_business_whose_switch_says_forge_has_a_clock(self):
        for word in ("github", "shadow", "forge"):
            self.turn_to(word)
            found = tickclock.clocked(self.broker.settings, {"example": API})
            self.assertEqual(sorted(found), ["example"] if word == "forge" else [], word)
        self.assertEqual((found["example"].repository, found["example"].file, found["example"].branch), (switch.REPO, "tick.yml", "main"))
        self.assertEqual(tickclock.clocked(self.broker.settings, {})["example"].url, "", "watched, though it can start none")

    def test_the_state_file_keeps_the_ticks_times(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIs(broker.state_file(self.broker, folder).stores["ticks"], self.broker.doors)


class Turning(switch.Ticks):
    """The switch turned as in the lab: a new start of the broker, with what its state file holds."""

    def change(self, word):
        """A merged change and the broker's start with it: what it knew comes from its state file."""
        kept = json.loads(json.dumps(self.broker.doors.snapshot(self.now)))
        self.turn_to(word)
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.broker.doors.restore(kept, self.now)
        self.broker.doors.counting("example", word)

    def later(self, seconds):
        self.now += seconds
        self.mono += seconds

    def who(self, side, run="100"):
        made = switch.forged() if side == "forge" else switch.tick_claims()
        return dict(made, run_id=run, iat=self.now - 1, nbf=self.now - 1, exp=self.now + 500)

    def pending(self, side, run="100"):
        return self.ask("GET", "/v1/lead/pending", self.who(side, run))[0]

    def setUp(self):
        super().setUp()
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.change("github")


class HandOver(Turning):
    """The sides change: neither acts while one of the other side may still be at it, and that one alone may say what it did."""

    def test_the_first_start_holds_github_back_from_nothing(self):
        self.assertEqual((self.broker.doors.handover("example"), self.turn(self.who("github"))[0]), (0.0, 200))

    def test_there_and_back(self):
        for old, new in (("github", "forge"), ("forge", "github")):
            with self.subTest(to=new):
                self.assertEqual(self.turn(self.who(old, "7"))[0], 200)
                self.later(60)
                self.change(new)
                # The one with its yes says what it did; it gets no second yes, and no other run of its side gets anything.
                self.assertEqual(self.pending(old, "7"), 200)
                self.assertEqual(self.turn(self.who(old, "7"))[0], 403)
                self.assertEqual((self.pending(old, "8"), self.turn(self.who(old, "8"))[0]), (403, 403))
                # The new side waits, over a restart too.
                self.assertEqual((self.pending(new), self.turn(self.who(new))[0]), (403, 403))
                self.later(ticks.HANDOVER_SECONDS - 50)
                self.change(new)
                self.assertEqual(self.turn(self.who(new))[0], 403)
                self.assertEqual(self.pending(old, "7"), 403, "its time is over before the new side's begins")
                self.later(51)
                self.assertEqual((self.pending(new), self.turn(self.who(new))[0], self.pending(old, "7")), (200, 200, 403))
        self.assertIn(ticks.HANDOVER, [line["why"] for line in self.broker.doors.observed("example", self.broker.settings.businesses[0].tick)["refused"]])

    def test_the_planner_watch_hears_that_github_s_tick_does_not_act(self):
        ref = switch.tick_claims()["workflow_ref"].replace("tick.yml", "planner-watch.yml")
        ask = {"schema": 1, "repo": "agents", "since": "2026-12-01T00:00:00Z"}
        def watch():
            made = dict(self.who("github"), workflow_ref=ref, job_workflow_ref=ref)
            made.pop("environment", None)
            status, answer = self.ask("POST", "/v1/sessions/runs/read", made, ask)
            return (status, answer.get("reason"), answer.get("switch")) if status == 403 else status
        self.assertNotEqual(watch(), 403)
        self.assertNotIsInstance(watch(), tuple)
        self.change("forge")
        self.assertEqual(watch(), (403, "githubs_tick_is_off", "forge"))
        self.later(ticks.HANDOVER_SECONDS)
        self.change("github")
        self.assertEqual(watch(), (403, ticks.HANDOVER, "github"))
        self.later(ticks.HANDOVER_SECONDS)
        self.assertNotIsInstance(watch(), tuple)
        self.assertEqual(self.broker.doors.observed("example", self.broker.settings.businesses[0].tick)["refused"], [], "no tick asked")

    def test_the_shadow_is_no_change_of_sides(self):
        self.change("shadow")
        self.assertEqual(self.turn(self.who("github"))[0], 200)
        self.change("github")
        self.assertEqual(self.turn(self.who("github"))[0], 200)

    def test_a_state_file_that_says_shadow_is_no_change_of_sides(self):
        self.broker.doors.restore({"turned": [["example", "shadow", self.now - 60]]}, self.now)
        self.broker.doors.counting("example", "shadow")
        self.assertEqual(self.turn(self.who("github"))[0], 200)

    def test_a_broker_that_lost_its_memory_lets_the_forge_wait(self):
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.change("forge")
        self.assertEqual(self.turn(self.who("forge"))[0], 403)
        self.later(ticks.HANDOVER_SECONDS)
        self.assertEqual(self.turn(self.who("forge"))[0], 200)

    def test_the_yes_is_on_disk_before_it_is_given(self):
        with tempfile.TemporaryDirectory() as folder:
            self.broker.state_store = broker.state_file(self.broker, folder)
            self.assertEqual(self.turn(self.who("github", "9"))[0], 200)
            with open(self.broker.state_store.path, encoding="utf-8") as handle:
                self.assertIn('"9.1"', handle.read())
            with mock.patch.object(self.broker.state_store, "write_once", side_effect=OSError("full")):
                self.assertEqual(self.turn(self.who("github", "10"))[0], 200)
            self.assertEqual(self.broker.doors.observed("example", self.broker.settings.businesses[0].tick)["yes_not_on_disk"], 1)

    def test_a_job_s_longest_life_fits(self):
        # The tick's own minutes: a run that moves a repository's tickets (input `way_back`) has longer, plans nothing and goes while the ticks are stopped.
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), ".github", "workflows", "tick.yml"), encoding="utf-8") as handle:
            (minutes,) = re.findall(r"(?m)^    timeout-minutes: \$\{\{ inputs\.way_back && [0-9]+ \|\| ([0-9]+) \}\}$", handle.read())
        minutes = int(minutes)
        self.assertLessEqual((minutes + 5) * 60, ticks.HANDOVER_SECONDS)
        self.assertLess(ticks.HANDOVER_SECONDS + tickclock.EVERY_SECONDS, tickclock.DEAD_SECONDS, "the first tick comes before anyone is told that none did")


class TheKeeper(unittest.TestCase):
    def test_the_doctor_is_watched_on_the_forge_and_github_s_planner_watch_is_not_started(self):
        lines, told, asked = [], [], []
        now = 1_800_000_000.0
        found = [None, (None, None), (7, now - 60), (7, now - 40 * 3600)]
        keeper = tickkeeper.TickKeeper({"example": ("o/agents", "main")}, "/nowhere", log=lambda **line: lines.append(line), notice=lambda *a: told.append(a), clock=lambda: now,
                                       send=lambda *a, **k: asked.append(a), on_forge={"example": lambda schedule: found.pop(0)}, doctors={"example": ("shift-doctor", 3600)},
                                       schedules={"example": (("planner-watch.yml", 1800),)})
        words = []
        for _ in range(4):
            words.append(keeper.watch_doctor("example", keeper.keep["example"], now))
            now += 1000
        self.assertEqual(words, ["doctor_forge_failed", "doctor_no_digest", "doctor_reporting", "doctor_silent_told"])
        found.append((7, now - 60))
        self.assertEqual(keeper.check("example"), "tick_on_the_forge")
        self.assertEqual((asked, len(told)), ([], 1))

    def test_it_stands_down_where_the_tick_is_on_the_forge(self):
        lines, asked = [], []
        keeper = tickkeeper.TickKeeper({"example": ("o/agents", "main"), "other": ("o/other", "main")}, "/nowhere", log=lambda **line: lines.append(line),
                                       send=lambda *a, **k: asked.append(a), on_forge={"example": lambda schedule: None})
        self.assertEqual(keeper.check("example"), "tick_on_the_forge")
        self.assertEqual(asked, [])
        self.assertNotEqual(keeper.check("other"), "tick_on_the_forge")


setUpModule = switch.setUpModule

if __name__ == "__main__":
    unittest.main()
