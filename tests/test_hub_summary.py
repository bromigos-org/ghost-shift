"""The hub's summary (scripts/agentlib/hubsummary.py): fixed
format from fixture hub data, and malformed data refused. The fixture is in
the shape hubsummary's docstring defines; the hub's live sources (ticket 2361
part 2) are not on main, so there is no real refresh to record it from.
No network."""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import hubsummary  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "hub_summary", "hub.json")
NOW = datetime(2026, 12, 17, 14, 5, tzinfo=timezone.utc)


def hub() -> dict:
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


class Format(unittest.TestCase):
    def test_the_whole_summary_from_the_fixture(self):
        self.assertEqual(hubsummary.summarise(hub(), now=NOW), (
            "Hub summary, refreshed 2026-12-17 14:00 UTC\n"
            "3 sources: 2 ok, 1 failed, 1 stale. 6 items: 3 open, 2 done, 1 blocked.\n"
            "\n"
            "- Plane (tickets): 4 items: 2 open, 1 done, 1 blocked\n"
            "- Calendar (calendar): 2 items: 1 open, 1 done (stale since 2026-12-15 09:00 UTC)\n"
            "- GitHub (pull_requests): failed (timeout)\n"
            "\n"
            "Blocked:\n"
            "- Plane: Mirror Linear comments into the internal workspace without copying any customer…\n"))

    def test_without_now_nothing_is_stale(self):
        text = hubsummary.summarise(hub())
        self.assertIn("3 sources: 2 ok, 1 failed. 6 items", text)
        self.assertNotIn("stale", text)

    def test_one_quiet_source(self):
        data = {"refreshed_at": "2026-12-17T06:00:00-08:00",
                "sources": [{"name": "Plane", "kind": "tickets", "status": "ok", "fetched_at": "2026-12-17T13:59:00Z", "items": []}]}
        self.assertEqual(hubsummary.summarise(data, now=NOW),
                         "Hub summary, refreshed 2026-12-17 14:00 UTC\n1 source: 1 ok. 0 items.\n\n- Plane (tickets): 0 items\n")

    def test_titles_are_one_line_and_short(self):
        blocked = hubsummary.summarise(hub()).split("Blocked:\n")[1].splitlines()
        self.assertEqual(len(blocked), 1)
        self.assertLessEqual(len(blocked[0]) - len("- Plane: "), hubsummary.MAX_TITLE)

    def test_valid_offset_at_hour_and_minute_limits(self):
        data = hub()
        data["refreshed_at"] = "2026-12-18T13:59:00+23:59"
        data["sources"][1]["fetched_at"] = "2026-12-14T09:01:00-23:59"
        self.assertEqual(hubsummary.summarise(data, now=NOW),
                         hubsummary.summarise(hub(), now=NOW))


class Refusals(unittest.TestCase):
    def refused(self, change, words):
        data = hub()
        change(data)
        with self.assertRaises(hubsummary.HubDataError) as caught:
            hubsummary.summarise(data, now=NOW)
        self.assertIn(words, str(caught.exception))

    def test_invalid_offset_minutes_are_refused(self):
        for offset in ("+00:60", "-01:99"):
            timestamp = "2026-12-17T14:00:00" + offset
            with self.subTest(offset=offset, field="refreshed_at"):
                self.refused(lambda d: d.update(refreshed_at=timestamp),
                             "refreshed_at: not an ISO 8601 time")
            with self.subTest(offset=offset, field="fetched_at"):
                self.refused(lambda d: d["sources"][0].update(fetched_at=timestamp),
                             "sources[0].fetched_at: not an ISO 8601 time")

    def test_each_bad_field_is_named(self):
        cases = [
            (lambda d: d.pop("refreshed_at"), "refreshed_at"),
            (lambda d: d.update(refreshed_at="yesterday"), "refreshed_at: not an ISO 8601 time"),
            (lambda d: d.update(refreshed_at="2026-12-17T14:00:00"), "has no zone"),
            (lambda d: d.update(refreshed_at="2026-12-17X14:00:00Z"), "refreshed_at: not an ISO 8601 time"),
            (lambda d: d.update(refreshed_at="2026-12-17 14:00:00Z"), "refreshed_at: not an ISO 8601 time"),
            (lambda d: d.update(refreshed_at="0001-01-01T00:00:00+01:00"), "refreshed_at: out of range"),
            (lambda d: d["sources"][0].update(fetched_at="2026-12-17X13:58:00Z"), "sources[0].fetched_at: not an ISO 8601 time"),
            (lambda d: d.update(sources=[]), "sources: expected a non-empty list"),
            (lambda d: d["sources"][0].update(status="partial"), "sources[0].status"),
            (lambda d: d["sources"][0]["items"][1].update(state="wip"), "sources[0].items[1].state"),
            (lambda d: d["sources"][0]["items"][0].update(title="  "), "sources[0].items[0].title"),
            (lambda d: d["sources"][1].pop("fetched_at"), "sources[1].fetched_at"),
            (lambda d: d["sources"][2].pop("error"), "sources[2].error"),
            (lambda d: d["sources"][2]["items"].append({"title": "x", "state": "open"}), "a failed source carries no items"),
            (lambda d: d["sources"][1].update(name="Plane"), "used twice"),
            (lambda d: d["sources"][0].update(items=None), "sources[0].items"),
        ]
        for change, words in cases:
            with self.subTest(words=words):
                self.refused(change, words)

    def test_not_an_object_and_a_naive_now(self):
        with self.assertRaises(hubsummary.HubDataError):
            hubsummary.summarise([])
        with self.assertRaises(hubsummary.HubDataError):
            hubsummary.summarise(hub(), now=datetime(2026, 12, 17))

    def test_the_input_is_not_changed(self):
        data = hub()
        before = copy.deepcopy(data)
        hubsummary.summarise(data, now=NOW)
        self.assertEqual(data, before)


if __name__ == "__main__":
    unittest.main()
