"""VECTOR counts every start it still waits for (control#5519): the
session store lists only the newest 100 asks (sessions/rounds.py MAX_SHOWN and
`_asks`), so a start still open behind 100 newer asks is not in that list. The
store also answers `open_starts`, every open start ask of the company counted
(sessions/rounds.py `_open_starts`, in the GET /v1/rounds answer), and the
rounds take that number off the free places."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import vectorrounds as V  # noqa: E402
import test_vectorrounds as TV  # noqa: E402  (its FakeStore answers as sessions/rounds.py does)

SHOWN = 100     # sessions/rounds.py MAX_SHOWN: the most asks GET /v1/rounds lists


def newer_closed(count: int) -> list:
    """`count` answered asks newer than any open start; the store lists the newest SHOWN of them, newest first."""
    return [{"id": "vra_" + f"{n:024x}", "move": "unstick", "ref": f"B-{500 + n}", "place": 0, "asked_at": "2026-12-22T11:00:00Z", "state": "done",
             "closed_by": "lead", "closed_at": "2026-12-22T11:00:00Z", "moved": True} for n in range(count)][:SHOWN]


def backwards(_instructions, shown):
    """A model that puts what it is offered in reverse: a start is asked for only when that changes the plan's order."""
    return json.dumps({"matters": "", "asks": [{"n": t["n"], "why": "It matters."} for t in shown["things"][::-1]]}), "a"


class OpenStarts(unittest.TestCase):
    def make(self, **companies):
        self.store = TV.FakeStore(**companies)
        settings = V.load_settings(json.dumps({"sessions_url": "http://store:8091", "gateway_url": "http://gateway:4000", "gateway_key_file": "/none",
                                               "models": ["a"], "companies": {s: {"name": s, "key_file": "/none"} for s in companies}}))
        return V.Rounds(settings, self.store, lambda instructions, text: backwards(instructions, json.loads(text)), clock=lambda: TV.NOW,
                        log=lambda **f: None)

    def ready(self):
        return [TV.row(f"B-{n}", "ready_not_started") for n in range(1, 9)]

    def shown(self, open_starts, in_use, capacity):
        seen = TV.seen(stuck=self.ready(), asks=newer_closed(120), in_use=in_use, capacity=capacity)
        seen["open_starts"] = open_starts
        self.assertEqual(len(seen["asks"]), SHOWN)
        self.assertFalse(any(a["move"] == "start" and a["state"] == "open" for a in seen["asks"]), "no open start is in the list")
        return seen

    def test_no_start_is_asked_when_the_open_ones_behind_100_newer_asks_fill_the_free_places(self):
        self.make(bromigos=self.shown(2, in_use=2, capacity=4)).step()
        self.assertEqual(self.store.asks, [], "two free places, two starts still open: nothing more to ask")

    def test_only_the_free_places_the_open_starts_leave_are_offered(self):
        self.make(bromigos=self.shown(2, in_use=0, capacity=4)).step()
        self.assertEqual([(m, r) for _c, m, r, _p in self.store.asks], [("start", "B-2")], "of the two it may still start")

    def test_rows_of_reads_the_stores_count_and_not_the_list(self):
        seen = self.shown(3, in_use=0, capacity=3)
        self.assertEqual([r["ref"] for r in V.rows_of("bromigos", seen) if r["move"] == "start"], [])
        self.assertEqual([r["ref"] for r in V.rows_of("bromigos", {**seen, "open_starts": 1}) if r["move"] == "start"], ["B-1", "B-2"])

    def test_a_store_that_does_not_say_counts_the_list_as_before(self):
        open_one = [{"id": "vra_" + "2" * 24, "move": "start", "ref": "B-1", "state": "open", "closed_at": None, "moved": False}]
        seen = TV.seen(stuck=self.ready(), asks=open_one, in_use=2, capacity=4)
        for count in (None, "2", True, -1):
            given = {**seen, **({"open_starts": count} if count is not None else {})}
            self.assertEqual([r["ref"] for r in V.rows_of("bromigos", given) if r["move"] == "start"], ["B-2"], count)


if __name__ == "__main__":
    unittest.main()
