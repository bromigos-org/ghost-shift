"""The reading in docs/proposal-backlog-2026-12-27.md holds under the
Shift doctor's own check (control#7103).

The page records the live count of proposals waiting for a ready label (81 at
2026-12-27T19:49:17Z, from the Status issue's headline, which the tick builds
from the same `sizes["proposed"]` as the feed's lane count the doctor reads).
It also records the verdict: within FLOW_PROPOSED_MAX, nothing filed, so the
trace of the ten oldest is not required. These tests take the count and the
time from the page itself. They put the count into a feed built by the real
planner and feed code, with a split parent beside a real proposal as in
control#6953, and run the doctor's existing `work_flowing` and
`check_work_flowing` on it. They do not use a hand-made backlog dict. If the
page's numbers or the limit change, the record and the check no longer agree,
and these tests fail.
"""

import pathlib
import re
import unittest

import fake_github as fx  # noqa: F401  (sets up the import path)

import test_sizecheck as ts
import test_status as tstatus
from agentlib import doctor

ROOT = pathlib.Path(__file__).resolve().parent.parent
RECORD = ROOT / "docs" / "proposal-backlog-2026-12-27.md"


def record() -> str:
    return RECORD.read_text(encoding="utf-8")


def reading() -> tuple[int, str]:
    """(the live count, its time) as the page states them in bold."""
    found = re.search(r"\*\*(\d+) proposals at (20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ)\.\*\*", record())
    if not found:
        raise AssertionError("the record states no live count in the form **N proposals at <time>.**")
    return int(found.group(1)), found.group(2)


def feed_with(count: int) -> dict:
    """The real feed (a split parent, app#40, beside a proposal, web#41), with
    `count` proposals: the feed lists at most 30 and counts the rest
    (feed.py MAX_PROPOSED, `omitted`), and its lane count covers them all."""
    gh = tstatus.proposals()
    gh.state_issue("Split", 11, [ts.split_line(f"size/app/40/{ts.EPOCH}")])
    built = tstatus.built(gh)
    real = tstatus.one(built["proposed"], "web", 41)
    parent = tstatus.one(built["proposed"], "app", 40)
    built["proposed"] = [real] * min(count, 30) + [parent]
    built["omitted"] = {**built.get("omitted", {}), "proposed": max(0, count - 30)}
    for lane in built["lanes"]:
        if lane["id"] == "proposed":
            lane["count"] = count
    return built


def verdict(count: int, taken_at: str) -> tuple[int, set]:
    numbers = doctor.work_flowing(feed_with(count))
    found = doctor.check_work_flowing({"taken_at": taken_at, "control_repo": "agents", "work_flow": numbers})
    return numbers["backlog"]["proposed"], {f.key for f in found}


class TheRecordedReading(unittest.TestCase):
    def test_the_doctors_check_finds_the_recorded_count_within_its_line(self):
        """The recorded count, at the recorded time, through the doctor's own check: counted as recorded, nothing filed.
        At the same time one proposal over the code's ceiling does file, so the recorded time is one the check reads
        (check_work_flowing answers nothing at all for a time it cannot parse) and the "nothing filed" is the check's."""
        count, at = reading()
        counted, found = verdict(count, at)
        self.assertEqual(counted, count, "work_flowing reads the feed's lane count, split parents left out")
        self.assertNotIn("work_flowing:proposed", found)
        _counted, over = verdict(doctor.FLOW_PROPOSED_MAX + 1, at)
        self.assertIn("work_flowing:proposed", over, "the check runs at the recorded time")

    def test_the_pages_ceiling_is_where_the_doctors_check_starts_filing(self):
        """The ceiling and margin the page states are the code's: at the stated ceiling the check files nothing, one
        over it files, and the margin is the recorded count under it. A page whose ceiling is not the check's fails."""
        count, at = reading()
        stated = re.search(r"That is (\d+) under the ceiling of (\d+)\.", record())
        self.assertIsNotNone(stated, "the record states its margin under the ceiling")
        margin, ceiling = int(stated.group(1)), int(stated.group(2))
        self.assertNotIn("work_flowing:proposed", verdict(ceiling, at)[1])
        self.assertIn("work_flowing:proposed", verdict(ceiling + 1, at)[1])
        self.assertEqual(margin, ceiling - count)

    def test_the_count_agents_6953_reported_would_still_file(self):
        """The check is not blind: the 151 of control#6953, as real proposals, is over the line."""
        reported = re.search(r"backlog proposed (\d+),", record())
        self.assertIsNotNone(reported)
        _counted, found = verdict(int(reported.group(1)), "2026-12-26T08:00:00Z")
        self.assertIn("work_flowing:proposed", found)


class TheRecordsNames(unittest.TestCase):
    def test_every_identifier_in_backticks_is_defined_in_scripts(self):
        """A name written as code on the page (`check_work_flowing`, `KeepCards.proposal_timed_out`, `proposals()`)
        is a word somewhere in scripts/; ids, keys and log text in backticks are not names and are skipped."""
        source = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "scripts").rglob("*.py"))
        names = [n for n in re.findall(r"`([^`\n]+)`", record()) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(\(\))?", n)]
        self.assertTrue(names)
        for name in names:
            for part in name.removesuffix("()").split("."):
                with self.subTest(name=name, part=part):
                    self.assertRegex(source, rf"\b{re.escape(part)}\b")


if __name__ == "__main__":
    unittest.main()
