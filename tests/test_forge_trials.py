"""Scheduled jobs GitHub's tick starts on the lab forge, to try them there
(docs/schedules.md, "A job tried on the lab forge")."""

import dataclasses
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import act  # noqa: E402
import doctor as doctor_steps  # noqa: E402
import fake_github as fx  # noqa: E402
from agentlib import config, doctor, forgejobs, forgestarts, planner, schedules, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from fake_github import TICK_RUN  # noqa: E402
from test_doctor_planner_history import RunsGitHub  # noqa: E402
from test_forge_starts import THERE, chain  # noqa: E402
from test_planner import NOW, SCHEDULE, FakeGitHub  # noqa: E402

ROOT = os.path.dirname(HERE)
GITHUB, FORGE = forgejobs.OTHER_SIDE.format(where="at GitHub"), forgejobs.OTHER_SIDE.format(where="on the lab's forge")
RUNS = {"control": ("schedule",)}


def actions(p, *kinds):
    return [a for a in p["actions"] if a["type"] in kinds]


def cfg(*trials):
    return dataclasses.replace(fx.cfg(), forge_runs=RUNS, forge_trials=trials)


def job(name="morning", when="weekdays 10:00"):
    one = schedules.parse(name, SCHEDULE.format(when=when.replace("hourly :30", "daily 00:30")))
    return dataclasses.replace(one, hourly=True) if when.startswith("hourly") else one       # only a doctor's file may say it


def started(at, name="morning", forge=False, nonce="a" * 32, cancel=False, number=501, **more):
    """A start's line in the Runs ledger, as a tick writes it."""
    words = {"schedule": name, "account": "1", "trial": "", "events": "", "late": "", **more, "nonce": nonce}
    text = starts.stamped(starts.schedule_start_marker(name, 1, TICK_RUN, cancel=cancel), "schedule", nonce, None if cancel else words,
                          (forgestarts.row("schedule", words) + "\n" if forge else "") + "note", cancel=cancel)
    return fx.comment(text, user=ACTIONS_BOT, at=at, id=number)


class OneSide(unittest.TestCase):
    """NOW is Friday 27 Nov 2026, noon; the job's time is 10:00."""

    def plan(self, *trials, lines=(), chains=(), runs=(), files=THERE, jobs=(), now=NOW, here=False):
        gh, settings = FakeGitHub(), cfg(*trials)
        gh.run_ledger(*lines)
        gh.runs = list(runs)
        place = forgestarts.Place(settings, {"chains": None if chains is None else list(chains), "files": files}, here)
        return planner.build_plan(settings, gh, now, 2, list(jobs) or [job()], forge=place)

    def does(self, p):
        return [a["id"] for a in actions(p, "schedule")], p["schedules"][0]["why"]

    def test_only_a_named_job_waits_for_the_lab(self):
        two = [job(), job("evening", "weekdays 11:00")]
        p = self.plan("morning", chains=None, jobs=two)
        self.assertEqual([a["id"] for a in actions(p, "schedule")], ["evening"], "the lab said nothing: the one tried there waits, and isn't GitHub's meanwhile")
        self.assertIn("the lab did not say what runs there", p["schedules"][0]["why"])
        self.assertEqual({a["id"] for a in actions(self.plan("morning", jobs=two), "schedule")}, {"morning", "evening"})

    def test_a_time_started_at_github_is_not_the_forges_when_its_name_is_added(self):
        line = started(fx.ago(hours=1))
        self.assertEqual(self.does(self.plan("morning", lines=[line])), ([], GITHUB))
        back = started(fx.ago(minutes=50), cancel=True, number=502)
        self.assertEqual(self.does(self.plan("morning", lines=[line, back]))[0], ["morning"], "taken back: it never ran")
        self.assertEqual(self.does(self.plan("morning", lines=[started(fx.ago(hours=26))]))[0], ["morning"], "yesterday's")

    def test_a_time_started_on_the_forge_is_not_githubs_when_its_name_is_taken_off(self):
        line = started(fx.ago(hours=1), forge=True)
        failed = chain(forgestarts.key_of(line), "schedule morning", "failed", at=fx.ago(hours=1), over=fx.ago(minutes=50))
        for said in (None, [], [failed]):
            with self.subTest(said=said):
                self.assertEqual(self.does(self.plan(lines=[line], chains=said)), ([], FORGE))
        self.assertEqual(self.does(self.plan("morning", lines=[line], chains=[failed]))[0], ["morning"], "still named: the forge tries it again itself")
        self.assertEqual(self.does(self.plan(lines=[started(fx.ago(hours=1), forge=True, events='[{"kind":"call"}]')]))[0], ["morning"], "an event's run takes no time")

    def test_a_run_that_ended_well_there_is_the_days_run(self):
        """Its digest is on the forge, where GitHub's tick doesn't look: without this it ran three times a day."""
        line = started(fx.ago(hours=1), forge=True)
        done = chain(forgestarts.key_of(line), "schedule morning", "over", at=fx.ago(hours=1), over=fx.ago(minutes=40))
        self.assertEqual(self.does(self.plan("morning", lines=[line], chains=[done])), ([], "already ran today, on the lab's forge"))

    def test_nor_as_a_late_run(self):
        late, soon = [job(when="weekdays 02:00")], [job(when="fri 02:00")]
        for jobs in (late, soon):
            line = started(fx.ago(hours=9), forge=True)
            self.assertEqual(actions(self.plan(jobs=jobs, lines=[line], chains=None), "schedule"), [])
            self.assertEqual(actions(self.plan("morning", jobs=jobs, lines=[started(fx.ago(hours=9))]), "schedule"), [])
            (missed,) = actions(self.plan("morning", jobs=jobs), "schedule")
            self.assertTrue(missed["late"], "missed on both: once, there")

    def test_several_times_and_every_hour(self):
        for when, at in (("daily 08:00,11:00", 50), ("hourly :30", 20)):
            jobs = [job(when=when)]
            for trials, forge, why in ((("morning",), False, GITHUB), ((), True, FORGE)):
                with self.subTest(when=when, forge=forge):
                    self.assertEqual(self.does(self.plan(*trials, jobs=jobs, lines=[started(fx.ago(minutes=at), forge=forge)])), ([], why))
                    self.assertEqual(self.does(self.plan(*trials, jobs=jobs, lines=[started(fx.ago(hours=4), forge=forge)]))[0], ["morning"], "an earlier time's")

    def test_a_start_the_lab_never_answered_is_asked_for_again_while_it_is_named(self):
        line = started(fx.ago(minutes=20), forge=True)
        self.assertEqual([a["type"] for a in actions(self.plan("morning", lines=[line]), "forge_start", "schedule")], ["forge_start"])
        self.assertEqual(actions(self.plan(lines=[line]), "forge_start", "schedule"), [])

    def test_a_tick_on_the_forge_doesnt_read_the_list(self):
        place = forgestarts.Place(cfg("morning"), {"chains": [], "files": THERE}, here=True)
        self.assertTrue(place.forge("schedule", job="evening"))
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            self.assertEqual(self.does(self.plan("morning", here=True)), ([], forgejobs.HELD))


class TheRest(unittest.TestCase):
    def test_act_goes_by_the_job_and_a_model_trial_stays(self):
        place = forgestarts.Place(cfg("morning"))
        goes = lambda a: place.forge("schedule", job=act.Actor.job_of(a))  # noqa: E731
        self.assertEqual([goes(a) for a in ({"id": "morning"}, {"id": "evening"}, {"id": "morning", "trial": "abc"})], [True, False, False])
        self.assertFalse(place.nowhere("schedule", job="evening"))

    def test_the_setting(self):
        self.assertEqual(fx.cfg().forge_trials, ())
        there = "\nforge_runs:\n  control: [schedule]\n"

        def loaded(more, trials):
            with tempfile.TemporaryDirectory() as folder:
                for name, text in (("business.yml", fx.BUSINESS + more), (config.FORGE_TRIALS, trials)):
                    if text is not None:
                        with open(os.path.join(folder, name), "w", encoding="utf-8") as out:
                            out.write(text)
                return config.load(os.path.join(folder, "business.yml")).forge_trials
        for more, wrong in ((there, "trials: morning\n"), (there, "trials: [a, a]\n"), (there, "jobs: [a]\n"), (there, "- a\n"), ("", "trials: [a]\n"), ("\nforge_runs:\n  control: [work]\n", "trials: [a]\n")):
            with self.assertRaises(config.ConfigError, msg=wrong):
                loaded(more, wrong)
        self.assertEqual((loaded(there, "trials: [a, b-2]\n"), loaded(there, None), loaded("", "trials: []\n")), (("a", "b-2"), (), ()))
        with self.assertRaisesRegex(config.ConfigError, "unknown key", msg="a key of business.yml stops every service whose image is older"):
            config.parse(fx.BUSINESS + there + "forge_trials: [a]\n")
        named = config.load(os.path.join(ROOT, "business.yml")).forge_trials
        self.assertLessEqual(set(named), {one.id for one in schedules.load_all(os.path.join(ROOT, "schedules"))})

    def test_the_doctor_names_it_and_doesnt_call_it_silent(self):
        class Away(RunsGitHub):
            """A control repository where no scheduled run is listed, and no digest. Its runs as `RunsGitHub` answers them; its issues by
            https://docs.github.com/en/rest/issues/issues#list-repository-issues (version 2022-11-28, read 2026-12-28)."""

            def paginate(self, path, params=None, key=None, max_pages=50):
                if path != "repos/acme/control/issues":
                    return super().paginate(path, params, key, max_pages)
                asked = {**self.PAGE, "labels": r"schedule:(morning|evening)", "state": "open|closed|all", "since": r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"}
                if key is not None or any(not re.fullmatch(asked.get(name, "(?!)"), str(value)) for name, value in (params or {}).items()):
                    raise GitHubError(422, "GET", path, "Validation Failed")
                return []
        away = Away([], [])
        away.runs["schedule.yml"] = []
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        seen = {name: "2026-12-01T00:00:00Z" for name in ("morning", "evening")}
        with tempfile.TemporaryDirectory() as folder:
            for name in seen:
                with open(os.path.join(folder, f"{name}.md"), "w", encoding="utf-8") as out:
                    out.write(SCHEDULE.format(when="daily 05:00"))
            health = doctor_steps.Collector(away, "acme", [], now, control_repo="control", schedules_dir=folder, schedules_seen=seen,
                                            forge_trials=("morning",)).schedule_health()
        found = doctor.check_silent_schedules({"schedule_health": health, "taken_at": doctor.iso(now), "control_repo": "control"})
        self.assertEqual({f.key: f.severity for f in found if "morning" in f.key}, {"silent_schedules:trial:morning": "info"})
        for script in ("doctor.py", "schedule.py"):
            with open(os.path.join(ROOT, "scripts", script), encoding="utf-8") as source:
                self.assertIn("forge_trials=cfg.forge_trials", source.read(), f"{script} tells the doctor the list")
        scan = {"id": "nightly", "kind": "security", "when": "daily 02:40", "interval_hours": 24, "scanned_at": "2026-12-26T11:00:00Z", "scan_due": "2026-12-27T10:40:00Z"}
        for more, keys in (({}, ["silent_schedules:scan:nightly"]), ({"on_trial": True}, ["silent_schedules:trial:nightly"])):
            github = {"schedule_health": {"schedules": [{**scan, "first_seen": doctor.iso(now), **more}]}, "taken_at": "2026-12-28T06:00:00Z", "control_repo": "control"}
            self.assertEqual([f.key for f in doctor.check_silent_schedules(github)], keys)
        self.assertTrue([f for f in found if "evening" in f.key and f.severity != "info"], "the other is judged as ever")


if __name__ == "__main__":
    unittest.main()
