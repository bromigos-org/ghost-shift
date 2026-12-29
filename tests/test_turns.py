"""Turns (docs/schedules.md, "Turns"): a job that covers one subject a run,
chosen by code from the date, with that turn's files and its own section of
the brief; and this business's jobs that use them, the UI scout and the UI
review, with the site keeper beside them ("The UI scout and the UI review",
"The site keeper"). No network.

    python3 -m unittest discover -s tests -v
"""

import os
import tempfile
import unittest
from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

import fake_github as fx

import schedule
from agentlib import schedules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEDULES = os.path.join(ROOT, "schedules")
LA = ZoneInfo("America/Los_Angeles")

JOB = """---
name: J
when: mon,wed,fri 06:30
tools: [github-read]
turns:
  site: ["app:docs/site.md"]
  phone: []
  watch: ["app:docs/watch.md#Tiles"]
---
Intro text for every turn.

## Turn: site

SITE BRIEF

## Turn: phone

PHONE BRIEF

## Turn: watch

WATCH BRIEF

## Output

COMMON OUTPUT
"""


def shipped(job_id):
    path = os.path.join(SCHEDULES, job_id + ".md")
    return schedules.load_one(SCHEDULES, job_id) if os.path.exists(path) else None


class Loader(unittest.TestCase):
    def test_turns_keep_their_order_and_files(self):
        job = schedules.parse("j", JOB)
        self.assertEqual(job.turns, (("site", ("app:docs/site.md",)), ("phone", ()), ("watch", ("app:docs/watch.md#Tiles",))))
        self.assertEqual(schedules.parse("j", JOB.replace("turns:\n  site: [\"app:docs/site.md\"]\n  phone: []\n  watch: [\"app:docs/watch.md#Tiles\"]\n", "")
                                         .replace("## Turn: site\n\nSITE BRIEF\n\n## Turn: phone\n\nPHONE BRIEF\n\n## Turn: watch\n\nWATCH BRIEF\n\n", "")).turns, ())

    def test_what_does_not_load(self):
        refused = {
            "one turn": JOB.replace("  phone: []\n  watch: [\"app:docs/watch.md#Tiles\"]\n", "").replace("## Turn: phone", "## Phone").replace("## Turn: watch", "## Watch"),
            "a list, not a mapping": JOB.replace("turns:\n  site: [\"app:docs/site.md\"]\n  phone: []\n  watch: [\"app:docs/watch.md#Tiles\"]\n", "turns: [site, phone]\n"),
            "a bad name": JOB.replace("  phone: []", "  Phone_App: []").replace("## Turn: phone", "## Phone"),
            "a file with ..": JOB.replace("app:docs/site.md", "app:../site.md"),
            "a file without a repository": JOB.replace("app:docs/site.md", "docs/site.md"),
            "six files": JOB.replace("  phone: []", "  phone: [\"a:1\", \"a:2\", \"a:3\", \"a:4\", \"a:5\", \"a:6\"]"),
            "a section for no turn": JOB.replace("## Turn: watch", "## Turn: tablet"),
            "sections without turns": JOB.replace("turns:\n  site: [\"app:docs/site.md\"]\n  phone: []\n  watch: [\"app:docs/watch.md#Tiles\"]\n", ""),
            "with the project rota": JOB.replace("tools: [github-read]", "tools: [github-read]\ncitations: true\nrota: projects"),
            "for a doctor": JOB.replace("tools: [github-read]", "tools: [github-read]\nkind: doctor"),
            "nine turns": JOB.replace("  phone: []", "".join(f"  t{n}: []\n" for n in range(7)) + "  phone: []"),
        }
        for why, text in refused.items():
            with self.subTest(why), self.assertRaises(schedules.ScheduleError):
                schedules.parse("j", text)


class WhichTurn(unittest.TestCase):
    def test_counted_from_the_jobs_run_days_since_the_start(self):
        job = schedules.parse("j", JOB)
        days = [date(2026, 1, 5), date(2026, 1, 7), date(2026, 1, 9), date(2026, 1, 12), date(2026, 11, 27), date(2026, 11, 30)]
        self.assertEqual([schedules.turn_of(job, day)[1] for day in days], ["site", "phone", "watch", "site", "watch", "site"])
        self.assertEqual(schedules.turn_of(job, date(2026, 1, 9))[2], ("app:docs/watch.md#Tiles",))

    def test_a_day_off_the_schedule_takes_the_next_run_days_turn(self):
        job = schedules.parse("j", JOB)
        self.assertEqual(schedules.turn_of(job, date(2026, 1, 6))[1], schedules.turn_of(job, date(2026, 1, 7))[1], "Tuesday is counted like Wednesday")

    def test_two_jobs_on_the_same_days_share_the_turn(self):
        other = schedules.parse("k", JOB.replace("06:30", "11:10").replace("tools: [github-read]", "tools: [web]\nmodel: local"))
        job = schedules.parse("j", JOB)
        for offset in range(60):
            day = date.fromordinal(date(2026, 12, 1).toordinal() + offset)
            self.assertEqual(schedules.turn_of(job, day)[1], schedules.turn_of(other, day)[1])


class Brief(unittest.TestCase):
    def test_only_this_turns_section_is_kept(self):
        text = schedules.turn_prompt(schedules.parse("j", JOB).prompt, "phone")
        self.assertIn("Intro text for every turn.", text)
        self.assertIn("PHONE BRIEF", text)
        self.assertIn("COMMON OUTPUT", text, "a level-2 heading after the turns is kept on every run")
        self.assertNotIn("SITE BRIEF", text)
        self.assertNotIn("WATCH BRIEF", text)

    def test_the_note_names_the_turn_the_round_and_the_files(self):
        job = schedules.parse("j", JOB)
        note, name, files = schedule.turn_note(job, datetime(2026, 11, 27, 12, 0, tzinfo=LA))
        self.assertEqual((name, files), ("watch", ("app:docs/watch.md#Tiles",)))
        self.assertIn("This run covers **`watch`** (turn 3 of 3); the next runs cover `site`, then `phone`.", note)
        self.assertIn("`app:docs/watch.md#Tiles`", note)
        note, name, files = schedule.turn_note(job, datetime(2026, 1, 7, 12, 0, tzinfo=LA))
        self.assertEqual((name, files), ("phone", ()))
        self.assertIn("no repository files of its own", note)

    def test_a_turns_files_follow_read_files_rules(self):
        cfg = fx.cfg()
        gh = mock.Mock()
        gh.file_text.side_effect = lambda org, name, path, ref: ("# Doc\n\n## Tiles\n\nbody\n", "sha")
        repos = [{"name": "app", "private": True, "visibility": "private", "default_branch": "main"},
                 {"name": "site", "private": False, "visibility": "public", "default_branch": "main"}]
        web = schedules.parse("j", JOB.replace("tools: [github-read]", "tools: [web]\nmodel: local"))
        with tempfile.TemporaryDirectory() as dest:
            problems = schedule.read_files(cfg, gh, web, repos, dest, ["app:docs/watch.md#Tiles", "site:docs/b.md"])
            self.assertEqual(os.listdir(dest), ["file--site--docs_b.md"], "a web job never reads a private file, in a turn either")
            self.assertTrue(any("never read by a job that reads the web" in p for p in problems))


class Prepared(unittest.TestCase):
    """The prepare job with a turns job: the brief keeps today's section, the
    note says which turn, and the turn's file is beside the snapshot."""

    def test_prepare_takes_todays_turn(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.contents[("app", "main", "docs/watch.md")] = "# Watch\n\n## Tiles\n\nThe SHIFT tile.\n\n## Other\n\nno\n"
        outputs = os.path.join(tmp.name, "out")
        env = {"IN_SCHEDULE": "j", "IN_ACCOUNT": "1", "GITHUB_OUTPUT": outputs, "RUNNER_TEMP": tmp.name, "GH_TOKEN": "t",
               "GITHUB_ACTOR": "alice", "GITHUB_TRIGGERING_ACTOR": "alice", "AGENT_ACCOUNT_COUNT": "1", "AGENTS_ENABLED": "true"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(schedule.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(schedule.runtime, "require_enabled", lambda *a, **k: None), \
                mock.patch.object(schedule.runtime, "require_control_repo", lambda cfg: None), \
                mock.patch.object(schedule.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(schedule.runtime, "github_from_env", lambda name: gh), \
                mock.patch.object(schedule.runtime, "now", lambda: fx.NOW), \
                mock.patch.object(schedule, "temp", lambda *parts: os.path.join(tmp.name, *parts)), \
                mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, JOB)):
            self.assertEqual(schedule.prepare(), 0)
        area = os.path.join(tmp.name, "area")
        schedule.handoff.unpack(os.path.join(tmp.name, "schedule-in.tar"), area)
        with open(os.path.join(area, "prompt.md"), encoding="utf-8") as handle:
            prompt = handle.read()
        # fx.NOW is Friday 2026-11-27 in Los Angeles: the third turn.
        self.assertIn("WATCH BRIEF", prompt)
        self.assertNotIn("SITE BRIEF", prompt)
        self.assertIn("This run covers **`watch`**", prompt)
        self.assertIn("Files named `file--<repository>--<path>`", prompt, "a turn's files get the files note")
        with open(os.path.join(area, "data", "file--app--docs_watch.md--tiles.md"), encoding="utf-8") as handle:
            self.assertIn("The SHIFT tile.", handle.read())


class ThisBusinesssJobs(unittest.TestCase):
    """The UI scout, the UI review and the site keeper, when this copy keeps
    them (a copy made for another business does not)."""

    def test_the_ui_scout(self):
        scout = shipped("ui-scout")
        if scout is None:
            self.skipTest("this copy keeps no UI scout")
        self.assertEqual((scout.tools, scout.model, scout.citations, scout.may_file), (("web",), "frontier", True, 0))
        self.assertEqual([name for name, _files in scout.turns], ["brodec.ai", "phone", "desktop", "watch", "lab-screens"])
        self.assertTrue(all(file.startswith("bromigOS:") for _name, files in scout.turns for file in files), "a web job's files are public ones")
        self.assertEqual(scout.mirrors, "brodec:DESIGN.md#App navigation")
        for name, _files in scout.turns:
            self.assertIn(f"## Turn: {name}\n", scout.prompt)
        self.assertIn("Text only", scout.prompt, "the brief says the job cannot see pictures")

    def test_the_ui_review(self):
        review = shipped("ui-review")
        if review is None:
            self.skipTest("this copy keeps no UI review")
        self.assertEqual((review.tools, review.model, review.citations, review.file_to, review.shape, review.may_file),
                         (("github-read", "tracker-read"), "frontier", True, "tracker", "ticket", schedules.ALL))
        self.assertNotIn("web", review.tools, "the job that reads our private design docs never reads the web")
        self.assertIn("brodec:media.toml", review.read_files)
        self.assertEqual(review.digests_from, ("ui-scout",), "the morning's research by its own name, not inside a list that is cut")
        self.assertEqual([name for name, _entries in review.turn_renders], [name for name, _files in review.turns], "our own renders for every surface")
        for name, files in review.turns:
            self.assertTrue(files, f"turn {name} reads our own docs")
            self.assertIn(f"## Turn: {name}\n", review.prompt)
        for rule in ("Icons over words", "explains itself on hover", "plain path first", "zooming in", "sample data", "newest platform features",
                     "never by sending people to GitHub", "vision model of a different model family", "65 characters"):
            self.assertIn(rule, review.prompt, rule)
        # Ghost Shift is the in-product name since 2026-12-02 (the owner): the public rules no longer ban it.
        self.assertNotIn('"Ghost Shift"', review.prompt)

    def test_scout_and_review_are_on_the_same_turn_every_day(self):
        scout, review = shipped("ui-scout"), shipped("ui-review")
        if scout is None or review is None:
            self.skipTest("this copy keeps no UI scout and review")
        self.assertEqual(scout.days, review.days)
        self.assertEqual([n for n, _f in scout.turns], [n for n, _f in review.turns])
        slots = schedules.times_of(scout)
        self.assertEqual(len(slots), len(schedules.times_of(review)), "a review for every scout run")
        for found, reviewed in zip(slots, schedules.times_of(review)):
            self.assertLess((found.hour, found.minute), (reviewed.hour, reviewed.minute), "the research comes first")
        seen = set()
        day = date(2026, 12, 1)
        for _ in range(15):
            if schedules.on_day(scout, day):
                for slot in range(len(slots)):
                    self.assertEqual(schedules.turn_of(scout, day, slot)[1], schedules.turn_of(review, day, slot)[1])
                    seen.add(schedules.turn_of(scout, day, slot)[1])
            day = date.fromordinal(day.toordinal() + 1)
        self.assertEqual(len(seen), len(scout.turns), "every surface comes round within two weeks")

    def test_the_site_keeper(self):
        keeper = shipped("site-keeper")
        if keeper is None:
            self.skipTest("this copy keeps no site keeper")
        self.assertEqual((keeper.tools, keeper.file_to, keeper.shape, keeper.citations, keeper.may_file),
                         (("github-read", "tracker-read", "media-read"), "tracker", "ticket", True, 2))
        self.assertIn("brodec:brodec.ai/src/content/site-features.json", keeper.read_files)
        self.assertIn("could not be read", keeper.prompt, "it says what to do without the feature list")


if __name__ == "__main__":
    unittest.main()
