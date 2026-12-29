"""Schedule files and due-ness, across the business time zone and DST."""

import os
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import schedules

LA = ZoneInfo("America/Los_Angeles")
HERE = os.path.dirname(os.path.abspath(__file__))


def make(when="weekdays 07:00", extra=""):
    return schedules.parse("job", f"---\nname: Job\nwhen: {when}\ntools: [github-read]\n{extra}---\nSay what happened in the last day.\n")


def utc(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


class Parsing(unittest.TestCase):
    def test_full_front_matter(self):
        s = schedules.parse("ci-doctor", "---\nname: CI doctor\nwhen: mon,thu 06:30\ntools: [github-read, web]\nmay_file: 3\nauto_start: false\nrepos: [app, site]\n---\nFind red builds and say why.\n")
        self.assertEqual((s.id, s.name, sorted(s.days), (s.at.hour, s.at.minute)), ("ci-doctor", "CI doctor", [0, 3], (6, 30)))
        self.assertEqual((s.tools, s.may_file, s.auto_start, s.repos), (("github-read", "web"), 3, False, ("app", "site")))
        self.assertTrue(s.allows_repo("app"))
        self.assertFalse(s.allows_repo("other"))
        self.assertIn("red builds", s.prompt)

    def test_defaults_file_nothing_and_start_nothing(self):
        s = make()
        self.assertEqual((s.may_file, s.auto_start, s.repos), (0, False, None))
        self.assertTrue(s.allows_repo("anything"))

    def test_day_words(self):
        self.assertEqual(sorted(make("daily 18:00").days), list(range(7)))
        self.assertEqual(sorted(make("weekdays 07:00").days), [0, 1, 2, 3, 4])
        self.assertEqual(sorted(make("weekends 09:00").days), [5, 6])
        self.assertEqual(sorted(make("fri 16:00").days), [4])

    def test_tickets_that_start_agents_are_only_for_schedules_that_cannot_read_outsider_text(self):
        base = "---\nname: X\nwhen: daily 08:00\ntools: {tools}\nmay_file: 2\nauto_start: true\n---\nA prompt that is long enough.\n"
        self.assertTrue(schedules.parse("x", base.format(tools="[github-read]")).auto_start)
        for tools in ("[web]", "[github-read, web]", "[web, github-read]"):
            with self.assertRaises(schedules.ScheduleError, msg=tools):
                schedules.parse("x", base.format(tools=tools))

    def test_visibility(self):
        self.assertEqual(make().visibility, "any")
        self.assertEqual(make(extra="visibility: public\n").visibility, "public")
        self.assertEqual(make(extra="visibility: private\n").visibility, "private")
        with self.assertRaises(schedules.ScheduleError):
            make(extra="visibility: internal\n")

    def test_rejects_bad_files(self):
        bad = {
            "bad id": ("Bad Id", "---\nname: X\nwhen: daily 08:00\ntools: [web]\n---\nA prompt that is long enough.\n"),
            "no front matter": ("x", "Just a prompt that is long enough.\n"),
            "unknown key": ("x", "---\nname: X\nwhen: daily 08:00\ntools: [web]\ncron: yes\n---\nA prompt that is long enough.\n"),
            "missing when": ("x", "---\nname: X\ntools: [web]\n---\nA prompt that is long enough.\n"),
            "bad time": ("x", "---\nname: X\nwhen: daily 25:00\ntools: [web]\n---\nA prompt that is long enough.\n"),
            "bad day": ("x", "---\nname: X\nwhen: someday 08:00\ntools: [web]\n---\nA prompt that is long enough.\n"),
            "unknown tool": ("x", "---\nname: X\nwhen: daily 08:00\ntools: [shell]\n---\nA prompt that is long enough.\n"),
            "no tools": ("x", "---\nname: X\nwhen: daily 08:00\ntools: []\n---\nA prompt that is long enough.\n"),
            "may_file too high": ("x", "---\nname: X\nwhen: daily 08:00\ntools: [web]\nmay_file: 99\n---\nA prompt that is long enough.\n"),
            "auto_start without tickets": ("x", "---\nname: X\nwhen: daily 08:00\ntools: [web]\nauto_start: true\n---\nA prompt that is long enough.\n"),
            "repo with a slash": ("x", "---\nname: X\nwhen: daily 08:00\ntools: [web]\nrepos: [\"a/b\"]\n---\nA prompt that is long enough.\n"),
            "no prompt": ("x", "---\nname: X\nwhen: daily 08:00\ntools: [web]\n---\n\n"),
        }
        for name, (schedule_id, text) in bad.items():
            with self.assertRaises(schedules.ScheduleError, msg=name):
                schedules.parse(schedule_id, text)


DOCTOR = "---\nname: Shift doctor\nwhen: hourly :20\nkind: doctor\ntools: [github-read, lab-read]\nlab_repo: lab\nmay_file: 3\n{extra}---\nWrite the opening from findings.md.\n"


class Doctor(unittest.TestCase):
    """`kind: doctor` (docs/shift-doctor.md): hourly, the lab's numbers, and
    tickets that come from its checks."""

    def test_the_doctor_front_matter(self):
        s = schedules.parse("shift-doctor", DOCTOR.format(extra=""))
        self.assertEqual((s.kind, s.hourly, s.at.minute, s.lab_repo, s.tools, s.may_file), ("doctor", True, 20, "lab", ("github-read", "lab-read"), 3))
        self.assertEqual(sorted(s.days), list(range(7)))

    def test_a_shift_doctor_file_loads(self):
        """From tests/fixtures: a copy for another business need not have a
        shift doctor (docs/new-business.md), so the engine's tests do not
        read this repository's."""
        s = schedules.load_one(os.path.join(HERE, "fixtures", "schedules"), "shift-doctor")
        self.assertEqual((s.kind, s.hourly, s.ghost_role, s.lab_repo), ("doctor", True, "ci_doctor", "lab"))
        self.assertIn("lab-read", s.tools)
        self.assertEqual(s.lab_ignore, ("*other-co*", "paused-*"))

    def test_this_repositorys_shift_doctor_loads_if_it_has_one(self):
        from agentlib import config
        directory = os.path.join(config.repo_root(), "schedules")
        if not os.path.isfile(os.path.join(directory, "shift-doctor.md")):
            self.skipTest("this business has no shift doctor")
        s = schedules.load_one(directory, "shift-doctor")
        self.assertEqual((s.kind, s.hourly), ("doctor", True))
        self.assertIn("github-read", s.tools)

    def test_lab_ignore(self):
        self.assertEqual(schedules.parse("x", DOCTOR.format(extra="")).lab_ignore, ())
        self.assertEqual(schedules.parse("x", DOCTOR.format(extra="lab_ignore: other-co\n")).lab_ignore, ("other-co",))
        self.assertEqual(schedules.parse("x", DOCTOR.format(extra="lab_ignore:\n  - \"*other-co*\"\n  - paused\n")).lab_ignore, ("*other-co*", "paused"))
        bad = {
            "a slash": 'lab_ignore: ["a/b"]\n',
            "a space": 'lab_ignore: ["a b"]\n',
            "a mapping": "lab_ignore:\n  a: b\n",
            "a number": "lab_ignore: [3]\n",
        }
        for name, extra in bad.items():
            with self.assertRaises(schedules.ScheduleError, msg=name):
                schedules.parse("x", DOCTOR.format(extra=extra))
        with self.assertRaises(schedules.ScheduleError, msg="a digest has no lab"):
            schedules.parse("x", "---\nname: X\nwhen: daily 08:00\ntools: [github-read]\nlab_ignore: [other-co]\n---\nA prompt that is long enough.\n")

    def test_doctor_rules(self):
        bad = {
            "auto_start on a doctor": DOCTOR.format(extra="auto_start: true\n"),
            "the web on a doctor": DOCTOR.replace("[github-read, lab-read]", "[github-read, web]").format(extra=""),
            "no github-read": DOCTOR.replace("[github-read, lab-read]", "[lab-read]").format(extra=""),
            "unknown kind": DOCTOR.replace("kind: doctor", "kind: nurse").format(extra=""),
            "a bad lab_repo": DOCTOR.replace("lab_repo: lab", "lab_repo: a/b").format(extra=""),
            "hourly digest": "---\nname: X\nwhen: hourly :05\ntools: [github-read]\n---\nA prompt that is long enough.\n",
            "lab-read on a digest": "---\nname: X\nwhen: daily 08:00\ntools: [github-read, lab-read]\n---\nA prompt that is long enough.\n",
            "bad minute": DOCTOR.replace(":20", ":75").format(extra=""),
        }
        for name, text in bad.items():
            with self.assertRaises(schedules.ScheduleError, msg=name):
                schedules.parse("x", text)

    def test_hourly_due_and_slot(self):
        s = schedules.parse("shift-doctor", DOCTOR.format(extra=""))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 20:19"), LA), "the slot before is still open")
        self.assertEqual(schedules.slot_start_utc(s, utc("2026-11-27 20:19"), LA), utc("2026-11-27 19:20"))
        self.assertFalse(schedules.is_due(s, utc("2026-11-27 08:19"), LA), "never carried over midnight")
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 08:20"), LA))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 20:20"), LA))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 20:59"), LA))
        self.assertTrue(schedules.is_due(s, utc("2026-11-29 03:45"), LA), "any day, any hour")
        self.assertEqual(schedules.slot_start_utc(s, utc("2026-11-27 20:45"), LA), utc("2026-11-27 20:20"))
        daily = make("daily 06:30")
        self.assertEqual(schedules.slot_start_utc(daily, utc("2026-11-27 20:45"), LA), schedules.start_of_day_utc(utc("2026-11-27 20:45"), LA))


class Due(unittest.TestCase):
    def test_due_from_the_scheduled_minute_local_time(self):
        s = make("weekdays 07:00")
        # Friday 27 November 2026, Pacific Standard Time (UTC-8).
        self.assertFalse(schedules.is_due(s, utc("2026-11-27 14:59"), LA))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 15:00"), LA))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 23:30"), LA), "a late tick the same day still runs")

    def test_the_window_closes(self):
        s = make("weekdays 07:00")
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 18:00"), LA, 3), "exactly three hours late")
        self.assertFalse(schedules.is_due(s, utc("2026-11-27 18:01"), LA, 3))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 18:01"), LA, 4))
        # Switched on at 18:22: only the 18:00 job is due, not the morning's.
        evening = make("daily 18:00")
        now = utc("2026-11-28 02:22")
        self.assertTrue(schedules.is_due(evening, now, LA, 3))
        self.assertFalse(schedules.is_due(make("daily 06:30"), now, LA, 3))
        self.assertFalse(schedules.is_due(make("fri 16:00"), now, LA, 2))

    def test_a_window_never_reaches_into_the_next_day(self):
        late = make("daily 23:00")
        self.assertTrue(schedules.is_due(late, utc("2026-11-28 07:30"), LA, 3))    # 23:30 Friday
        self.assertFalse(schedules.is_due(late, utc("2026-11-28 08:30"), LA, 3))   # 00:30 Saturday

    def test_summer_time_shifts_the_utc_hour(self):
        s = make("weekdays 07:00")
        # Wednesday 1 July 2026, Pacific Daylight Time (UTC-7).
        self.assertFalse(schedules.is_due(s, utc("2026-07-01 13:59"), LA))
        self.assertTrue(schedules.is_due(s, utc("2026-07-01 14:00"), LA))

    def test_the_weekday_is_the_local_one(self):
        weekdays, weekends = make("weekdays 18:00"), make("weekends 18:00")
        # Saturday 03:00 UTC is still Friday 19:00 in Los Angeles.
        self.assertTrue(schedules.is_due(weekdays, utc("2026-11-28 03:00"), LA))
        self.assertFalse(schedules.is_due(weekends, utc("2026-11-28 03:00"), LA))
        # Monday 05:00 UTC is still Sunday 21:00 in Los Angeles.
        self.assertFalse(schedules.is_due(weekdays, utc("2026-11-30 05:00"), LA))
        self.assertTrue(schedules.is_due(weekends, utc("2026-11-30 05:00"), LA))

    def test_not_due_before_its_time_or_on_other_days(self):
        self.assertFalse(schedules.is_due(make("mon 08:00"), utc("2026-11-27 20:00"), LA))
        self.assertTrue(schedules.is_due(make("fri 08:00"), utc("2026-11-27 20:00"), LA))
        self.assertFalse(schedules.is_due(make("fri 16:00"), utc("2026-11-27 20:00"), LA))

    def test_spring_forward_a_time_that_does_not_exist_runs_after_the_jump(self):
        # 8 March 2026: 02:00 PST jumps to 03:00 PDT. 02:30 never happens.
        s = make("daily 02:30")
        self.assertFalse(schedules.is_due(s, utc("2026-03-08 09:59"), LA))  # 01:59 PST
        self.assertTrue(schedules.is_due(s, utc("2026-03-08 10:00"), LA))   # 03:00 PDT

    def test_fall_back_a_time_that_happens_twice_is_due_at_the_first(self):
        # 1 November 2026: 02:00 PDT falls back to 01:00 PST. 01:30 happens twice.
        s = make("daily 01:30")
        self.assertFalse(schedules.is_due(s, utc("2026-11-01 08:29"), LA))  # 01:29 PDT
        self.assertTrue(schedules.is_due(s, utc("2026-11-01 08:30"), LA))   # 01:30 PDT, first time
        self.assertTrue(schedules.is_due(s, utc("2026-11-01 09:30"), LA))   # 01:30 PST, second time

    def test_today_is_the_local_day(self):
        now = utc("2026-11-27 20:00")  # Friday noon in Los Angeles
        self.assertEqual(schedules.start_of_day_utc(now, LA), utc("2026-11-27 08:00"))
        self.assertTrue(schedules.created_today(utc("2026-11-27 08:00"), now, LA))
        self.assertFalse(schedules.created_today(utc("2026-11-27 07:59"), now, LA), "23:59 the evening before, local time")
        self.assertTrue(schedules.created_today(utc("2026-11-28 07:59"), now, LA))

    def test_start_of_day_on_the_days_the_clock_changes(self):
        self.assertEqual(schedules.start_of_day_utc(utc("2026-03-08 20:00"), LA), utc("2026-03-08 08:00"))
        self.assertEqual(schedules.start_of_day_utc(utc("2026-11-01 20:00"), LA), utc("2026-11-01 07:00"))

    def test_other_time_zones(self):
        berlin = ZoneInfo("Europe/Berlin")
        s = make("daily 09:00")
        self.assertFalse(schedules.is_due(s, utc("2026-11-27 07:59"), berlin))
        self.assertTrue(schedules.is_due(s, utc("2026-11-27 08:00"), berlin))


if __name__ == "__main__":
    unittest.main()
