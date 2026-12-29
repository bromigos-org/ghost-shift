"""Several runs a day, the gateway's model, and free when nothing moved
(docs/schedules.md: `when`, "Which model", "Free when nothing moved",
"When a job is due"). Fixtures only: made-up jobs and runs."""

from __future__ import annotations

import dataclasses
import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

import fake_github as fx
import test_review_and_schedule as T
from fake_github import NOW, FakeGitHub

from agentlib import feed, handoff, markers, planner, policy, quiet, schedules

import schedule  # scripts/schedule.py (the tests put scripts/ on the path)

LA = ZoneInfo("America/Los_Angeles")
JOB = """---
name: Morning
when: {when}
tools: [github-read]
{extra}---
Report on the repositories in scope, bluntly, with every claim sourced.
"""


def job(when="daily 06:35,10:35,14:35", extra=""):
    return schedules.parse("morning", JOB.format(when=when, extra=extra))


def local_cfg(**more):
    return dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive", schedule_gateway_model="big-model", **more)


class SeveralTimesADay(unittest.TestCase):
    def test_the_grammar(self):
        three = job()
        self.assertEqual([t.strftime("%H:%M") for t in three.times], ["06:35", "10:35", "14:35"])
        self.assertEqual(three.at.strftime("%H:%M"), "06:35")
        self.assertEqual(job("daily 07:00").times, (), "one time a day is as before")
        for bad in ("daily 10:35,06:35", "daily 06:35,07:00", "daily 06:35,06:35", "daily " + ",".join(f"{h:02d}:05" for h in range(0, 18, 2)),
                    "daily 06:35;10:35", "daily 06:35,"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                job(bad)

    def test_due_once_a_slot_until_the_window_or_the_next_slot(self):
        three = job("daily 06:35,08:35,14:35")
        at = lambda h, m: datetime(2026, 12, 1, h, m, tzinfo=LA)  # noqa: E731
        self.assertFalse(schedules.is_due(three, at(6, 0), LA, 3))
        self.assertTrue(schedules.is_due(three, at(6, 40), LA, 3))
        self.assertTrue(schedules.is_due(three, at(8, 34), LA, 3), "slot 0 lasts until slot 1")
        self.assertEqual(schedules.slot_of(three, at(8, 36)), 1)
        self.assertFalse(schedules.is_due(three, at(12, 0), LA, 3), "slot 1's window ended at 11:35")
        self.assertTrue(schedules.is_due(three, at(14, 40), LA, 3))
        self.assertEqual(schedules.slot_start_utc(three, at(15, 0), LA), at(14, 35).astimezone(timezone.utc))
        self.assertEqual(feed.next_time(three, at(9, 0).astimezone(timezone.utc), LA), at(14, 35).astimezone(timezone.utc))
        self.assertEqual(feed.next_time(three, at(15, 0).astimezone(timezone.utc), LA), datetime(2026, 12, 2, 6, 35, tzinfo=LA).astimezone(timezone.utc))

    def test_turns_count_slots(self):
        text = JOB.format(when="daily 07:10,15:10", extra='turns:\n  one: []\n  two: []\n  three: []\n')
        turned = schedules.parse("t", text + "\n## Turn: one\n\nA\n\n## Turn: two\n\nB\n\n## Turn: three\n\nC\n")
        day = date(2026, 12, 1)
        names = [schedules.turn_of(turned, day, 0)[1], schedules.turn_of(turned, day, 1)[1], schedules.turn_of(turned, day + timedelta(days=1), 0)[1]]
        self.assertEqual(len(set(names)), 3, "each slot takes the next turn")

    def test_the_rota_shares_every_project_over_the_slots(self):
        class Registry:
            def kept(self):
                return [type("P", (), {"name": n})() for n in ("app", "Beta", "core", "docs", "edge")]
        covered = [{"name": n} for n in ("app", "Beta", "core", "docs", "edge")]
        slotted = job("daily 05:45,11:45")
        first = schedule.rota_today(Registry(), covered, datetime(2026, 12, 1, 6, 0, tzinfo=LA), slotted)[1]
        second = schedule.rota_today(Registry(), covered, datetime(2026, 12, 1, 12, 0, tzinfo=LA), slotted)[1]
        self.assertEqual(sorted(first + second, key=str.lower), ["app", "Beta", "core", "docs", "edge"])
        self.assertFalse(set(first) & set(second))


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()

    def plan(self, jobs, cfg=None, accounts=2):
        return planner.build_plan(cfg or fx.cfg(), self.gh, NOW, accounts, jobs)

    def test_one_run_a_slot(self):
        # NOW is 12:00 in Los Angeles: the 11:30 slot.
        slotted = job("daily 06:30,11:30,17:30")
        (run,) = [a for a in self.plan([slotted])["actions"] if a["type"] == "schedule"]
        self.assertEqual(run["id"], "morning")
        # A run in the morning's slot does not take this one; one since 11:30 does.
        self.gh.schedule_runs = [dict(fx.run("schedule morning", status="completed"), created_at=fx.ago(hours=5))]
        self.assertEqual(len([a for a in self.plan([slotted])["actions"] if a["type"] == "schedule"]), 1)
        self.gh.schedule_runs = [dict(fx.run("schedule morning", status="completed"), created_at=fx.ago(minutes=20))]
        p = self.plan([slotted])
        self.assertEqual([a for a in p["actions"] if a["type"] == "schedule"], [])
        self.assertIn("already ran this slot (11:30)", p["schedules"][0]["why"])

    def test_benched_accounts_never_hold_back_a_job_on_the_labs_model(self):
        # Both accounts reported a limit: nothing that spends one may start.
        self.gh.state_issue("Accounts", 1, [fx.limit(1, "work app#1", run=fx.work_run("app", 1)), fx.limit(1, "work app#2", run=fx.work_run("app", 2)),
                                           fx.limit(2, "work app#3", run=fx.work_run("app", 3)), fx.limit(2, "work app#4", run=fx.work_run("app", 4))])
        lab, claude = job("daily 11:30"), schedules.parse("claude", JOB.format(when="daily 11:30", extra="model: frontier\n"))
        gateway = schedules.parse("brief", JOB.format(when="daily 11:30", extra="model: gateway\n"))
        held = policy.load(os.path.join(os.path.dirname(__file__), "..", "policy.yml"))
        loose = dataclasses.replace(held, schedule_order=(("at_once", 3), ("local_at_once", 2), ("starts_per_tick", 20)))
        p = planner.build_plan(local_cfg(), self.gh, NOW, 2, [lab, claude, gateway], ghost_policy={"policy": loose})
        started = {a["id"]: a["account"] for a in p["actions"] if a["type"] == "schedule"}
        self.assertEqual(sorted(started), ["brief", "claude", "morning"], "the lab's model and the gateway's run; the Claude job runs on the gateway")
        self.assertTrue(all(account in (1, 2) for account in started.values()))
        fallback = {a["id"]: a.get("fallback") for a in p["actions"] if a["type"] == "schedule"}
        self.assertEqual(fallback, {"brief": None, "claude": "no_room", "morning": None}, "docs/schedules.md, \"Claude, in order\"")
        self.assertIn("pushed coding into a bench", {s["id"]: s.get("model_note") for s in p["schedules"]}["claude"])
        self.assertEqual(p["accounts"]["limited"].keys(), {"1", "2"})


class GatewayModel(unittest.TestCase):
    def test_which_jobs_take_it(self):
        brief = job("daily 07:05", extra="model: gateway\n")
        self.assertEqual(schedules.model_of(brief, local_cfg()), "gateway")
        self.assertEqual(schedule.model_purpose(local_cfg(), brief), ("gateway", "schedule-local"), "the gateway key, never a Claude token")
        with self.assertRaises(schedules.ScheduleError):
            schedules.model_of(brief, dataclasses.replace(local_cfg(), schedule_gateway_model=""))
        with self.assertRaises(schedules.ScheduleError):
            schedules.model_of(brief, dataclasses.replace(local_cfg(), schedule_local_model=""))
        self.assertEqual(schedules.MODELS, ("local", "gateway", "frontier"))

    def test_the_keys_are_opt_in(self):
        plain = job("daily 07:05")
        self.assertEqual((plain.skip_unchanged, plain.quiet_hours, plain.model), (False, 24, ""))
        quiet_job = job("daily 07:05", extra="skip_unchanged: true\nquiet_hours: 12\n")
        self.assertEqual((quiet_job.skip_unchanged, quiet_job.quiet_hours), (True, 12))
        for extra in ("quiet_hours: 12\n", "skip_unchanged: yes please\n", "skip_unchanged: true\nquiet_hours: 0\n"):
            with self.assertRaises(schedules.ScheduleError, msg=extra):
                job("daily 07:05", extra=extra)


class Quiet(unittest.TestCase):
    def test_the_clock_is_left_out_and_the_date_kept(self):
        a = quiet.fingerprint(["#12 open since 2026-11-30, updated 10:35, 3 hours ago", "2026-12-01T10:35:00Z"])
        b = quiet.fingerprint(["#12 open since 2026-11-30, updated 14:35, 7 hours ago", "2026-12-01T14:35:12Z"])
        self.assertEqual(a, b)
        self.assertNotEqual(a, quiet.fingerprint(["#12 open since 2026-11-30, updated 14:35, 7 hours ago", "2026-12-02T14:35:12Z"]))
        self.assertNotEqual(a, quiet.fingerprint(["#13 open since 2026-11-30, updated 10:35, 3 hours ago", "2026-12-01T10:35:00Z"]))

    def test_due(self):
        written = NOW - timedelta(hours=3)
        self.assertEqual(quiet.due(None, "a", None, NOW, 24)[0], True)
        self.assertEqual(quiet.due("a", "b", written, NOW, 24), (True, "the inputs changed"))
        self.assertEqual(quiet.due("a", "a", written, NOW, 24), (False, "the same inputs as the last written run"))
        self.assertEqual(quiet.due("a", "a", written, NOW, 2)[0], True, "something is written every quiet_hours")

    def test_substance(self):
        morning = "## Brief\n\n- 3 PRs merged since 2026-11-30 07:05\n- Nothing waits on you (as of 07:05 today)\n"
        afternoon = "## Brief\n\n- 3 PRs merged since 2026-12-01 13:05\n- Nothing waits on you (as of 13:05 today)\n"
        self.assertTrue(quiet.same_substance(morning, afternoon))
        self.assertFalse(quiet.same_substance(morning, afternoon + "- brodec CI is red on main\n"))
        self.assertFalse(quiet.same_substance("", morning))

    def test_marks(self):
        body = "Digest\n" + quiet.inputs_marker("0123456789abcdef") + "\n" + quiet.found_marker(False, "repeat")
        self.assertEqual((quiet.read_inputs(body), quiet.read_found(body)), ("0123456789abcdef", (False, "repeat")))
        once = quiet.with_checked(body, 41, "2026-12-01T18:35:00Z")
        twice = quiet.with_checked(once, 42, "2026-12-01T22:35:00Z")
        self.assertEqual(quiet.read_checked(twice), (42, "2026-12-01T22:35:00Z"))
        self.assertEqual(twice.count("agent-schedule-checked"), 1, "only the newest mark")
        self.assertEqual(quiet.inputs_marker("not hex"), "")


class Run(T.Base):
    """The model's job and the file job, with a `skip_unchanged` job on the
    gateway's model."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="morning", IN_ACCOUNT="1")
        self.text = JOB.format(when="daily 07:05,13:05", extra="model: gateway\nskip_unchanged: true\n")
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, self.text)),
                        mock.patch.object(schedule.config, "load", lambda path=None: local_cfg())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("schedule-area", "prompt.md", "Report on the repositories in scope.")
        self.put(os.path.join("schedule-area", "data"), "app.json", {"repo": "app", "open": [12], "taken": "2026-12-01T10:35:00Z"})

    def run_model(self, env=None, answers=None):
        asked = []

        def fake_local(prompt_text, data_dir, **kwargs):
            asked.append(kwargs["model"])
            return (answers or {}).get(kwargs["model"]) or {"ok": True, "text": "# Brief\n\nAll green.", "turns": 1, "limited": False, "error": "",
                                                            "usage": None, "resets_at": None}

        values = {"SCHEDULE_MODEL": "gateway", "SCHEDULE_GATEWAY_KEY": "gateway-key-value-123", **(env or {})}
        with mock.patch.dict(os.environ, values), mock.patch.object(schedule.localmodel, "run", fake_local), \
             mock.patch.object(schedule.claude_cli, "ensure_cli", side_effect=AssertionError("no Claude")):
            self.assertEqual(schedule.run(), 0)
        taken = handoff.take(os.path.join(self.tmp.name, "schedule-out.tar"), os.path.join(self.tmp.name, f"t{len(asked)}{os.urandom(2).hex()}"),
                             schedule.OUT_FILES, 10 ** 7)
        with open(taken["run.json"]) as handle:
            result = json.load(handle)
        with open(taken["answer.md"]) as handle:
            return asked, result, handle.read()

    def test_the_gateway_model_writes_it(self):
        asked, result, answer = self.run_model()
        self.assertEqual((asked, result["model"], result["fell_back"]), (["big-model"], "big-model", ""))
        self.assertEqual(answer, "# Brief\n\nAll green.")
        self.assertRegex(result["fingerprint"], r"^[0-9a-f]{16}$")

    def test_a_run_with_questions_left_leaves_no_fingerprint(self):
        """The next run asks them, though its inputs are the same: it is not skipped as "nothing new"."""
        left = {"ok": True, "text": "# Brief", "turns": 1, "limited": False, "error": "", "usage": None, "resets_at": None, "late": ["experiment #2"]}
        self.assertEqual(self.run_model(answers={"big-model": left})[1]["fingerprint"], "")

    def test_an_unreachable_gateway_model_falls_back_and_says_so_first(self):
        down = {"ok": False, "text": "", "turns": 1, "limited": False, "error": "the model gateway could not be reached", "usage": None, "resets_at": None}
        asked, result, answer = self.run_model(answers={"big-model": down})
        self.assertEqual(asked, ["big-model", "hive"])
        self.assertEqual(result["model"], "hive")
        self.assertIn("big-model: the model gateway could not be reached", result["fell_back"])
        self.assertTrue(answer.startswith("*Written by the lab's model (hive): big-model could not answer"), answer[:80])

    def test_the_same_inputs_skip_the_model_and_the_file_job_marks_the_digest(self):
        _asked, first, _answer = self.run_model()
        written = (NOW - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        asked, second, answer = self.run_model(env={"QUIET_PREVIOUS": first["fingerprint"], "QUIET_WRITTEN_AT": written})
        self.assertEqual((asked, second["skipped"], answer), ([], True, ""))
        self.assertEqual(second["quiet"], "the same inputs as the last written run")
        # Past quiet_hours, or with other inputs, the model is asked again.
        stale = (NOW - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(self.run_model(env={"QUIET_PREVIOUS": first["fingerprint"], "QUIET_WRITTEN_AT": stale})[0], ["big-model"])
        self.assertEqual(self.run_model(env={"QUIET_PREVIOUS": "0" * 16, "QUIET_WRITTEN_AT": written})[0], ["big-model"])
        # The file job: no digest, the newest one marked as checked by this run.
        self.control.digest(40, "morning", body="# Brief\n\nAll green.\n" + quiet.inputs_marker(first["fingerprint"]), created=fx.ago(hours=6))
        self.put("schedule-file", "tickets.json", {"digest": "", "tickets": [], "notes": [], "result": second})
        with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "77"}):
            self.assertEqual(schedule.file(), 0)
        self.assertEqual(self.control.did("create_issue"), [])
        ((_, _, number, body),) = self.control.did("update_issue")
        self.assertEqual((number, quiet.read_checked(body)[0]), (40, 77))

    def test_a_web_job_with_the_same_inputs_skips_before_it_searches(self):
        """The docs say what the code does. The fingerprint covers
        the prompt, the files and the feeds, taken before the model starts;
        a web job whose inputs are the same skips without searching."""
        self.text = JOB.replace("tools: [github-read]", "tools: [web]").format(when="daily 07:05,13:05", extra="model: gateway\nskip_unchanged: true\n")
        self.assertEqual(schedules.parse("morning", self.text).tools, ("web",))
        _asked, first, _answer = self.run_model()
        written = (NOW - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        asked, second, answer = self.run_model(env={"QUIET_PREVIOUS": first["fingerprint"], "QUIET_WRITTEN_AT": written})
        self.assertEqual((asked, second["skipped"], answer), ([], True, ""), "no model, so no search")

    def test_a_written_digest_carries_its_inputs_and_whether_it_found_something(self):
        _asked, result, _answer = self.run_model()
        self.control.digest(40, "morning", body="# Brief\n\n- All green.\n- Nothing waits on you as of 07:05.\n", created=fx.ago(hours=6))
        for digest, word in (("# Brief\n\n- All green.\n- Nothing waits on you as of 13:05.\n", "repeat"),
                             ("# Brief\n\n- All green.\n- brodec CI went red at 12:40.\n", "new")):
            self.control.log.clear()
            self.put("schedule-file", "tickets.json", {"digest": digest, "tickets": [], "notes": [], "result": result})
            with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "78"}):
                schedule.file()
            ((_, _, title, body, _labels, _a),) = self.control.did("create_issue")
            self.assertEqual(quiet.read_inputs(body), result["fingerprint"])
            self.assertEqual(quiet.read_found(body), (word == "new", word), word)
            self.assertIn("model big-model", body)
            self.assertEqual(title, "Morning: 2026-11-27")

    def test_a_window_job_says_the_dates_it_covers(self):
        recap = schedules.parse("recap", JOB.format(when="mon,thu 16:10", extra="window_days: 7\n"))
        self.assertEqual(schedule.window_of(recap, "2026-12-01"), "2026-11-24 to 2026-12-01")
        self.assertEqual(schedule.window_of(job(), "2026-12-01"), "2026-12-01")


class Feed(unittest.TestCase):
    """The status feed's words for a run, which the session store counts
    (sessions/stats.py `found_of`)."""

    def entry(self, gh, jobs):
        return next(s for s in feed.build(fx.cfg(), gh, {"schedules": []}, jobs, NOW)["schedules"] if s["id"] == "morning")

    def a_run(self, run_id, minutes):
        return dict(fx.run("schedule morning", status="completed"), id=run_id, conclusion="success", created_at=fx.ago(minutes=minutes),
                    run_started_at=fx.ago(minutes=minutes))

    def test_a_run_that_checked_and_found_nothing_new(self):
        gh = FakeGitHub()
        gh.schedule_runs = [self.a_run(901, 30)]
        gh.digest(40, "morning", body="# Brief\n" + quiet.found_marker(True, "new") + "\n" + quiet.checked_marker(901, fx.ago(minutes=25)),
                  created=fx.ago(hours=5))
        entry = self.entry(gh, [job("daily 06:30,11:30")])
        self.assertEqual((entry["last_words"], entry["last_skipped"], entry["last_found"]), ("checked, nothing new", True, False))

    def test_a_new_report_and_a_repeat(self):
        for word, words, found in (("new", "a new digest", True), ("repeat", "a digest that repeats the last one", False)):
            gh = FakeGitHub()
            gh.schedule_runs = [self.a_run(902, 30)]
            gh.digest(41, "morning", body="# Brief\n" + quiet.found_marker(found, word), created=fx.ago(minutes=20))
            entry = self.entry(gh, [job("daily 06:30,11:30")])
            self.assertEqual((entry["last_words"], entry["last_found"], entry["last_skipped"]), (words, found, False), word)

    def test_a_run_whose_model_did_not_answer_says_which_and_why(self):
        gh = FakeGitHub()
        gh.schedule_runs = [dict(self.a_run(904, 30), conclusion="failure")]
        gh.digest(43, "morning", body="**The scheduled job did not produce a digest.**\n" + quiet.failed_marker("morning", "hive", "lab", "http_401"),
                  created=fx.ago(minutes=20), labels=["digest"])
        entry = self.entry(gh, [job("daily 11:30")])
        self.assertEqual(entry["last_words"], "failed: hive (the lab's model) refused the key (HTTP 401)")

    def test_a_digest_without_marks_reads_as_before(self):
        gh = FakeGitHub()
        gh.schedule_runs = [self.a_run(903, 30)]
        gh.digest(42, "morning", body="# Brief", created=fx.ago(minutes=20))
        entry = self.entry(gh, [job("daily 11:30")])
        self.assertEqual((entry["last_words"], entry["last_found"], entry["last_skipped"]), ("digest only", None, False))

if __name__ == "__main__":
    unittest.main()


class SilentButChecked(unittest.TestCase):
    """The shift doctor's silent-schedule check (agentlib/doctor.py) knows a
    run that checked and found nothing new from a job that died."""

    def check(self, item):
        import test_doctor_health as H
        from agentlib import doctor
        return doctor.check_silent_schedules({"org": "acme", "control_repo": "agents", "taken_at": H.iso(H.TAKEN),
                                              "schedule_health": {"runs_from": H.ago(days=15), "schedules": [item], "workflows": []}})

    def test_a_checked_run_is_not_a_dead_loop_and_a_quiet_job_is_not_missing(self):
        import test_doctor_health as H
        slotted = job("daily 06:35,10:35,14:35", extra="skip_unchanged: true\n")
        self.assertEqual(schedules.interval_hours(slotted), 16.0, "14:35 to 06:35 the next day")
        item = H.schedule_item(when=slotted.when, interval=schedules.interval_hours(slotted), runs=[H.run(7, H.ago(hours=3))],
                               digests=[H.digest(5, H.ago(hours=20))])
        self.assertEqual(self.check(item)[0].facts["problems"], ["success_without_digest"], "without its mark it looks dead")
        self.assertEqual(self.check(dict(item, checked_runs=[7], quiet_hours=24)), [])
        # Nothing written for longer than twice its interval and its quiet hours (32 h here): still silent.
        quiet_dead = dict(item, checked_runs=[7], quiet_hours=12, digests=[H.digest(5, H.ago(hours=40))])
        self.assertIn("no_digest", self.check(quiet_dead)[0].facts["problems"])
