"""The design judge's pick (docs/schedules.md, "The design pick"): option sets
in this repository, the oldest not yet picked handed to the run with its brief
and its pictures, and the marker that makes the next run take the next set.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import struct
import tempfile
import unittest
import zlib

import fake_github as fx

import schedule
from agentlib import optionsets, schedules


def png(width=8, height=6) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


JOB = ("---\nname: Design pick\nwhen: daily 09:00\ntools: [github-read, tracker-read]\nmodel: gateway\ncitations: true\n"
       "option_sets: design/options\n{extra}---\nPick one option of the set.\n")


class OptionSets(unittest.TestCase):
    TREE = ["design/options/2026-12-02-nav/brief.md", "design/options/2026-12-02-nav/nav-a-dark.png", "design/options/2026-12-02-nav/nav-b-dark.png",
            "design/options/2026-12-02-nav/notes.txt", "design/options/2026-12-03-diagrams/brief.md", "design/options/2026-12-03-diagrams/b-light.webp",
            "design/options/no-brief/a.png", "design/options/2026-12-02-nav/deep/c.png", "docs/x.md"]

    def test_sets_markers_and_the_order(self):
        found = optionsets.sets(self.TREE, "design/options")
        self.assertEqual(list(found), ["2026-12-02-nav", "2026-12-03-diagrams"])
        self.assertEqual(found["2026-12-02-nav"]["pictures"], ["design/options/2026-12-02-nav/nav-a-dark.png", "design/options/2026-12-02-nav/nav-b-dark.png"])
        done = optionsets.picked(["x " + optionsets.marker("2026-12-02-nav") + " y", "<!-- agent-design-pick set=BAD -->"])
        self.assertEqual(done, {"2026-12-02-nav"})
        self.assertEqual(optionsets.next_set(found, done), "2026-12-03-diagrams")
        self.assertIsNone(optionsets.next_set(found, done | {"2026-12-03-diagrams"}))
        self.assertEqual([optionsets.option_of(p) for p in ("x/nav-b-light.png", "x/a-dark.png", "x/sheet.png")], ["B", "A", "sheet"])

    def test_the_key_loads_and_refuses_what_it_cannot_carry(self):
        job = schedules.parse("design-pick", JOB.format(extra="renders_max: 24\n"))
        self.assertEqual((job.option_sets, job.renders_max), ("design/options", 24))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("design-pick", JOB.format(extra="").replace("design/options", "../x"))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("design-pick", JOB.format(extra='renders: ["brodec:x"]\n'))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("design-pick", JOB.format(extra="").replace("citations: true\n", ""))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("design-pick", JOB.format(extra="").replace("[github-read, tracker-read]", "[web]"))

    def test_prepare_hands_the_oldest_unpicked_set_to_the_run(self):
        cfg = fx.cfg()
        gh = fx.FakeGitHub()
        gh.add_repo(cfg.control_repo)
        gh.trees = {cfg.control_repo: self.TREE}
        gh.contents[(cfg.control_repo, "main", "design/options/2026-12-03-diagrams/brief.md")] = "Which diagram style? ACME-1."
        gh.binaries = {(cfg.control_repo, "main", "design/options/2026-12-03-diagrams/b-light.webp"): png()}
        gh.digest(5, "design-pick", body="picked " + optionsets.marker("2026-12-02-nav"))
        job = schedules.parse("design-pick", JOB.format(extra=""))
        with tempfile.TemporaryDirectory() as dest:
            note = schedule.write_option_set(cfg, gh, job, dest)
            with open(os.path.join(dest, "_renders.json")) as handle:
                renders = json.load(handle)["renders"]
            with open(os.path.join(dest, optionsets.FILE)) as handle:
                chosen = json.load(handle)
            with open(os.path.join(dest, "_option-set--brief.md")) as handle:
                brief = handle.read()
        self.assertIn("2026-12-03-diagrams", note)
        self.assertEqual(chosen["set"], "2026-12-03-diagrams")
        self.assertEqual([(r["shows"], r["width"]) for r in renders], [("Option B: b-light.webp", 8)])
        self.assertTrue(brief.startswith("Address: https://github.com/") and "Which diagram style?" in brief)
        gh.digest(6, "design-pick", body=optionsets.marker("2026-12-03-diagrams"))
        with tempfile.TemporaryDirectory() as dest:
            self.assertIn("No option set waits", schedule.write_option_set(cfg, gh, job, dest))


if __name__ == "__main__":
    unittest.main()
