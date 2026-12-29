"""The UI review's desktop turn (schedules/ui-review.md): it reads
BRODEC's desktop audit and looks at six of the desktop's own `desktop-*`
renders, a different six each time the turn comes round (`renders_rotate`,
docs/schedules.md), decided by the date and the slot alone.

    python3 -m unittest tests.test_ui_review_desktop -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
import schedule  # noqa: E402
from agentlib import schedules  # noqa: E402
from test_visionjudge import png  # noqa: E402

SCREENS = 27
UI_REVIEW = os.path.join(ROOT, "schedules", "ui-review.md")


def ui_review() -> schedules.Schedule:
    with open(UI_REVIEW, encoding="utf-8") as handle:
        return schedules.parse("ui-review", handle.read())


def desktop_runs(job, count: int) -> list[tuple[date, int]]:
    """The first `count` (date, slot) runs on or after 2027-01-04 whose turn is the desktop's."""
    out, day = [], date(2027, 1, 4)
    while len(out) < count:
        if schedules.on_day(job, day):
            for slot in range(len(schedules.times_of(job))):
                if schedules.turn_of(job, day, slot)[1] == "desktop":
                    out.append((day, slot))
        day += timedelta(days=1)
    return out[:count]


@unittest.skipUnless(os.path.isfile(UI_REVIEW), "a copy of the engine without this business's schedules/")
class DesktopTurn(unittest.TestCase):
    def setUp(self):
        self.job = ui_review()
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("brodec")
        # BRODEC's media manifest: the desktop's own screens, and other renders the glob must not take.
        self.gh.contents[("brodec", "main", "media.toml")] = 'format = 1\nrepo = "brodec"\n' + "".join(
            f'\n[[assets]]\nid = "desktop-screen-{n:02d}"\nout = ["docs/images/desktop/{n}.png"]\nshows = "desktop screen {n}"\n'
            for n in range(1, SCREENS + 1)) + '\n[[assets]]\nid = "play-phone-02-vector"\nout = ["store/02.png"]\nshows = "phone"\n'
        self.gh.binaries = {("brodec", "main", f"docs/images/desktop/{n}.png"): png(8, 6) for n in range(1, SCREENS + 1)}
        self.repos = [{"name": "brodec", "private": True, "visibility": "private", "default_branch": "main"}]

    def fetched(self, day: date, slot: int) -> list[str]:
        entries = schedules.renders_for(self.job, schedules.turn_of(self.job, day, slot)[1])
        with tempfile.TemporaryDirectory() as dest:
            problems = schedule.write_renders(fx.cfg(), self.gh, self.job, entries, self.repos, dest,
                                              schedules.render_round(self.job, day, slot))
            with open(os.path.join(dest, "_renders.json")) as handle:
                listed = json.load(handle)["renders"]
            for entry in listed:
                self.assertTrue(os.path.isfile(os.path.join(dest, entry["file"])))
        self.assertEqual(problems, [], "every render read; rotating, none is said to be left out")
        return [entry["id"] for entry in listed]

    def test_the_desktop_turn_reads_the_audit_and_the_desktops_own_renders(self):
        files = dict(self.job.turns)["desktop"]
        self.assertIn("brodec:docs/DESKTOP_AUDIT.md", files)
        self.assertEqual(schedules.renders_for(self.job, "desktop"), ("brodec:desktop-*",))
        self.assertTrue(self.job.renders_rotate)
        self.assertEqual(self.job.renders_max, 0, "six a run: the default")
        prompt = schedules.turn_prompt(self.job.prompt, "desktop")
        self.assertIn("file--brodec--docs_DESKTOP_AUDIT.md", prompt)
        self.assertEqual(schedule.read_file_name("brodec", "docs/DESKTOP_AUDIT.md"), "file--brodec--docs_DESKTOP_AUDIT.md")

    def test_six_desktop_renders_a_run_and_a_different_six_on_the_next(self):
        runs = desktop_runs(self.job, 5)
        seen = [self.fetched(day, slot) for day, slot in runs]
        for ids in seen:
            self.assertEqual(len(ids), 6)
            self.assertTrue(all(i.startswith("desktop-") for i in ids), ids)
        self.assertTrue(set(seen[0]).isdisjoint(seen[1]), "the next desktop turn looks at six others")
        self.assertEqual(set().union(*seen), {f"desktop-screen-{n:02d}" for n in range(1, SCREENS + 1)},
                         "all 27 come round within five desktop turns")
        self.assertEqual(self.fetched(*runs[0]), seen[0], "a retry of the same run sees the same six")

    def test_a_render_that_cannot_be_read_gives_its_place_to_the_next(self):
        day, slot = desktop_runs(self.job, 1)[0]
        first = self.fetched(day, slot)
        broken = int(first[0].rsplit("-", 1)[1])
        self.gh.binaries[("brodec", "main", f"docs/images/desktop/{broken}.png")] = b"not a picture"
        entries = schedules.renders_for(self.job, "desktop")
        with tempfile.TemporaryDirectory() as dest:
            problems = schedule.write_renders(fx.cfg(), self.gh, self.job, entries, self.repos, dest, schedules.render_round(self.job, day, slot))
            with open(os.path.join(dest, "_renders.json")) as handle:
                ids = [e["id"] for e in json.load(handle)["renders"]]
        self.assertEqual(len(ids), 6)
        self.assertEqual(ids[:5], first[1:])
        self.assertTrue(any("not a picture" in p for p in problems))


class Rotation(unittest.TestCase):
    JOB = "---\nname: J\nwhen: mon 06:30\ntools: [github-read]\n{extra}---\nA prompt long enough to load.\n"

    def test_the_key(self):
        loaded = schedules.parse("j", self.JOB.format(extra="renders: [\"app:desktop-*\"]\nrenders_rotate: true\n"))
        self.assertTrue(loaded.renders_rotate)
        self.assertFalse(schedules.parse("j", self.JOB.format(extra="renders: [\"app:x\"]\n")).renders_rotate)
        for bad in ("renders_rotate: true\n", "renders: [\"app:x\"]\nrenders_rotate: yes please\n", "renders: [\"app:x\"]\nrenders_rotate: 1\n"):
            with self.subTest(bad), self.assertRaises(schedules.ScheduleError):
                schedules.parse("j", self.JOB.format(extra=bad))

    def test_rounds_take_consecutive_groups_and_wrap(self):
        items = list(range(10))
        self.assertEqual(schedules.rotated(items, 4, 0)[:4], [0, 1, 2, 3])
        self.assertEqual(schedules.rotated(items, 4, 1)[:4], [4, 5, 6, 7])
        self.assertEqual(schedules.rotated(items, 4, 2)[:4], [8, 9, 0, 1])
        self.assertEqual(schedules.rotated(items[:3], 4, 7), [0, 1, 2], "no more than a run takes: all, in order")

    def test_a_job_without_turns_moves_on_each_run(self):
        loaded = schedules.parse("j", self.JOB.format(extra="renders: [\"app:desktop-*\"]\nrenders_rotate: true\n"))
        mondays = [d for d in (date(2027, 1, 4) + timedelta(days=n) for n in range(21)) if schedules.on_day(loaded, d)]
        rounds = [schedules.render_round(loaded, d) for d in mondays]
        self.assertEqual([b - a for a, b in zip(rounds, rounds[1:])], [1, 1])


if __name__ == "__main__":
    unittest.main()
