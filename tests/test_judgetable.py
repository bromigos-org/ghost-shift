"""The design judge over a table of screens (agentlib/judgetable.py; the
`judge` key of a schedule; docs/schedules.md, "The design judge's table")."""
import json
import os
import tempfile
import unittest

import fake_github as fx
import schedule
from agentlib import judgetable, schedules
from test_visionjudge import png

TABLE = """## Every screen

Some words first.

| Screen | What it shows | Verdict (audit) | Verdict (judge) | Pictures |
|---|---|---|---|---|
| Home | VECTOR's chat | Rework: one inbox | pending | home, home-session |
| Board | Every company's work | Keep, becomes Work | pending | board |
| The panel | VECTOR, arrivals | Keep | pending | panel |
| Settings | Account and look | Keep | pending | settings |

After the table.
"""

JOB = """---
name: Judge
when: monthly 28 04:00
enabled: false
tools: [github-read]
model: local
may_file: 0
repos: [brodec]
read_files: ["brodec:docs/AUDIT.md#Every screen"]
judge: "brodec:docs/AUDIT.md#Every screen"
renders: ["brodec:desktop-*"]
---
Write a short note under the table.

## Acceptance

- A person can tell what this screen is for within five seconds.
"""


class Table(unittest.TestCase):
    def test_rows_are_read_from_the_named_columns(self):
        rows = judgetable.rows(TABLE)
        self.assertEqual([r["screen"] for r in rows], ["Home", "Board", "The panel", "Settings"])
        self.assertEqual(rows[0]["pictures"], ["home", "home-session"])
        self.assertEqual(rows[1]["audit"], "Keep, becomes Work")

    def test_a_table_without_the_columns_or_rows_is_refused(self):
        for bad in ("| A | B |\n|---|---|\n| x | y |\n", "| Screen | Verdict (audit) | Pictures |\n|---|---|---|\n",
                    "| Screen | Verdict (audit) | Pictures |\n|---|---|---|\n| x | Keep |\n", "no table"):
            with self.subTest(bad), self.assertRaises(judgetable.TableError):
                judgetable.rows(bad)

    def test_a_picture_is_the_shortest_asset_id_ending_in_its_name(self):
        ids = ["desktop-board", "desktop-company-board", "desktop-board-card", "desktop-home"]
        self.assertEqual(judgetable.asset_for("board", ids), "desktop-board")
        self.assertEqual(judgetable.asset_for("company-board", ids), "desktop-company-board")
        self.assertEqual(judgetable.asset_for("desktop-home", ids), "desktop-home")
        self.assertIsNone(judgetable.asset_for("nothing", ids))
        self.assertIsNone(judgetable.asset_for("x", ["a-x", "b-x"]), "two of the same length: no guess")

    def test_agreement_is_decided_by_code(self):
        self.assertTrue(judgetable.audit_keeps("Keep"))
        self.assertTrue(judgetable.audit_keeps("Keep."))
        self.assertFalse(judgetable.audit_keeps("Keep, becomes Work"))
        self.assertFalse(judgetable.audit_keeps("Rework: one inbox"))
        self.assertTrue(judgetable.agrees("Keep", "pass"))
        self.assertFalse(judgetable.agrees("Keep", "fail"))
        self.assertTrue(judgetable.agrees("Merge into Work", "fail"))
        self.assertFalse(judgetable.agrees("Merge into Work", "pass"))
        self.assertIsNone(judgetable.agrees("Keep", "unavailable"))


class Job(unittest.TestCase):
    def test_the_judge_key_and_its_refusals(self):
        loaded = schedules.parse("j", JOB)
        self.assertEqual(loaded.judge, "brodec:docs/AUDIT.md#Every screen")
        for old, new in (('judge: "brodec:docs/AUDIT.md#Every screen"', 'judge: "brodec:docs/OTHER.md#Every screen"'),
                         ("model: local", "model: frontier"), ("may_file: 0", "may_file: 1"), ('renders: ["brodec:desktop-*"]\n', ""),
                         ("## Acceptance", "## Other")):
            with self.subTest(old), self.assertRaises(schedules.ScheduleError):
                schedules.parse("j", JOB.replace(old, new))

    def test_a_judge_job_loads_from_its_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "judge.md"), "w", encoding="utf-8") as handle:
                handle.write(JOB)
            job = schedules.load_one(folder, "judge")
        self.assertFalse(job.enabled, "never by the clock")
        self.assertEqual((job.model, job.may_file, job.judge), ("local", 0, "brodec:docs/AUDIT.md#Every screen"))

    def test_the_shipped_job_loads(self):
        """Bromigos's own job, where this copy keeps it (a copy for another
        business has no Bromigos schedules: skipped, not failed)."""
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "schedules")
        if not os.path.isfile(os.path.join(folder, "desktop-audit-judge.md")):
            self.skipTest("this copy keeps no desktop-audit-judge job")
        job = schedules.load_one(folder, "desktop-audit-judge")
        self.assertFalse(job.enabled, "never by the clock")
        self.assertEqual((job.model, job.may_file, job.judge), ("local", 0, "brodec:docs/DESKTOP_AUDIT.md#Every screen"))

    def test_a_judge_job_fetches_more_than_six_renders(self):
        manifest = "format = 1\n" + "".join(f'\n[[assets]]\nid = "desktop-s{n}"\nout = ["docs/images/desktop/s{n}.png"]\n' for n in range(8))
        gh = fx.FakeGitHub()
        gh.add_repo("brodec")
        gh.contents[("brodec", "main", "media.toml")] = manifest
        gh.binaries = {("brodec", "main", f"docs/images/desktop/s{n}.png"): png(8, 6) for n in range(8)}
        repos = [{"name": "brodec", "private": True, "visibility": "private", "default_branch": "main"}]
        job = schedules.parse("j", JOB)
        with tempfile.TemporaryDirectory() as dest:
            schedule.write_renders(fx.cfg(), gh, job, job.renders, repos, dest)
            with open(os.path.join(dest, "_renders.json")) as handle:
                self.assertEqual(len(json.load(handle)["renders"]), 8)

    def test_each_row_is_judged_and_the_table_is_written_by_code(self):
        job = schedules.parse("j", JOB)
        asked = []

        def judge(cfg, renders, title, acceptance, key):
            asked.append((title, [r["caption"] for r in renders], acceptance, key))
            return {"verdict": {"Home": "fail", "Board": "pass", "The panel": "pass"}.get(title, "unavailable"), "summary": f"{title} seen",
                    "points": [{"severity": "should", "plain": "A word where an icon goes", "where": "top bar"}] if title == "Home" else [],
                    "note": "the judge did not answer" if title == "Settings" else ""}

        with tempfile.TemporaryDirectory() as data:
            os.makedirs(os.path.join(data, "renders"))
            listed = []
            for n, name in enumerate(["home", "home-session", "board", "panel"], 1):
                with open(os.path.join(data, "renders", f"{n}.png"), "wb") as handle:
                    handle.write(png(8, 6))
                listed.append({"n": n, "id": f"desktop-{name}", "file": f"renders/{n}.png", "shows": name})
            schedule.write_json(os.path.join(data, "_renders.json"), {"renders": listed})
            with open(os.path.join(data, schedule.read_file_name("brodec", "docs/AUDIT.md", "Every screen")), "w") as handle:
                handle.write("Address: x\n\n" + TABLE)
            text, record, line = schedule.judge_table(fx.cfg(), job, data, "gateway-key-value-123", judge=judge)
        self.assertEqual(sorted(t for t, *_ in asked), ["Board", "Home", "The panel"], "a row with no picture is not sent")
        home = next(a for a in asked if a[0] == "Home")
        self.assertEqual(len(home[1]), 2)
        self.assertIn("within five seconds", home[2])
        self.assertIn("Rework: one inbox", home[2], "the audit's verdict goes as context")
        by = {r["screen"]: r for r in record}
        self.assertEqual((by["Home"]["agree"], by["Board"]["agree"], by["The panel"]["agree"], by["Settings"]["agree"]), (True, False, True, None))
        self.assertIn("| Home | Rework: one inbox | fail | yes |", text)
        self.assertIn("They disagree (1): for the lead.** Board", text)
        self.assertIn("Settings (no picture for settings)", text)
        self.assertIn("A word where an icon goes (where: top bar)", text)
        self.assertIn("2 agree, 1 disagree, 1 not judged", line)

    def test_an_unreadable_table_judges_nothing(self):
        job = schedules.parse("j", JOB)
        with tempfile.TemporaryDirectory() as data:
            text, record, line = schedule.judge_table(fx.cfg(), job, data, "k", judge=lambda *a: self.fail("asked"))
        self.assertEqual(record, [])
        self.assertIn("Not judged", text)
        self.assertIn("could not be read", line)


if __name__ == "__main__":
    unittest.main()
