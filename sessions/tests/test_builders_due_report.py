"""The store's builder-lane counts for the lead's pass (builders.py `due_split`, read by
`Store.builders_due`, `GET /v1/builders/due`; control#5034): which cards the lead may ask
a builder for, exactly as before, and how many it may not, by reason. Needs no database:
the cards are shaped as the Command Center makes them (overview.py `_command_one`, its
`others`; the kinds `stuck` and `proposal` at overview.py, `tracker_item` and `intake` at
tracker.py, `ghost_ask` at overview.py)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import builders as B  # noqa: E402
import test_builders as TB  # noqa: E402  (the store's own builder harness: a real Postgres, SESSIONS_TEST_DSN)

LANE = "A builder takes it: work on the engine or the lab"


def card(ref, kind="stuck", session="ses_a", mover="builder", **more):
    return {"short_id": ref, "session_id": session, "kind": kind, "mover": mover, "title": f"Card {ref}", "waits_for": LANE,
            "at": "2026-12-22T10:00:00Z", "labels": [], **more}


def origin_of(provable):
    asked = []

    def origin(session_id):
        asked.append(session_id)
        return "system" if session_id in provable else None
    return origin, asked


class DueSplit(unittest.TestCase):
    def test_held_by_reason_and_eligible_counted(self):
        others = [card("GS-1", session="ses_1"), card("GS-2", session="ses_2"), card("GS-3", session="ses_3"),
                  card("ticket 10", "tracker_item", "ses_p"), card("ticket 11", "tracker_item", "ses_p"),
                  card("ticket 12", "intake", "ses_p"), card("GS-4", "proposal", "ses_4"), card("GS-5", "ghost_ask", "ses_5"),
                  card("GS-6", "deadline", "ses_6"), card("GS-7", session="ses_7"), card(None, session="ses_8"),
                  card("GS-9", session="ses_9", mover="vector")]
        origin, asked = origin_of({"ses_1", "ses_2"})
        start, eligible, held = B.due_split(others, {"GS-7"}, origin)
        self.assertEqual([c["card"] for c in start], ["GS-1", "GS-2"])
        self.assertEqual(eligible, 2)
        self.assertEqual(held, {"tracker_item": 2, "approval": 2, "ghost_question": 1, "other_kind": 1, "not_provable": 1,
                                "builder_open": 1, "no_ref": 1, "over_list": 0})
        self.assertEqual(asked, ["ses_1", "ses_2", "ses_3"], "origin asked only for a ghost's card with no builder, as before")

    def test_every_builder_lane_card_is_counted_once(self):
        others = [card("GS-1", session="ses_1"), card("GS-1", session="ses_1"), card("ticket 10", "tracker_item"),
                  card("ticket 10", "tracker_item"), card("GS-2", session="ses_2")]
        origin, _ = origin_of({"ses_1"})
        start, eligible, held = B.due_split(others, set(), origin)
        self.assertEqual(([c["card"] for c in start], eligible), (["GS-1"], 1))
        self.assertEqual(sum(held.values()) + eligible, 3, "three distinct cards: one eligible, two held")

    def test_the_list_stays_fifty_and_the_rest_are_over_the_list(self):
        others = [card(f"GS-{n}", session=f"ses_{n}") for n in range(1, 61)]
        origin, _ = origin_of({f"ses_{n}" for n in range(1, 61)})
        start, eligible, held = B.due_split(others, set(), origin)
        self.assertEqual((len(start), eligible, held["over_list"]), (50, 60, 10))
        self.assertEqual([c["card"] for c in start], [f"GS-{n}" for n in range(1, 51)], "oldest first, as listed")

    def test_the_cards_listed_are_the_same_as_before(self):
        # The list the store built before the counts (sessions.py `builders_due` at b947596), for the same cards.
        others = [card("GS-1", session="ses_1", labels=["infra"]), card("ticket 10", "tracker_item"), card("GS-2", session="ses_2"),
                  card("GS-3", session="ses_3"), card("GS-1", session="ses_1")]
        origin, _ = origin_of({"ses_1", "ses_3"})
        busy = {"ses_3"}

        def before():
            cards, seen = [], set()
            for c in others:
                ref = c.get("short_id")
                if c.get("mover") != "builder" or not isinstance(ref, str) or ref in seen or ref in busy or c.get("session_id") in busy:
                    continue
                if c.get("kind") != "stuck" or origin(c.get("session_id")) is None:
                    continue
                seen.add(ref)
                cards.append({"card": ref, "title": str(c.get("title") or "")[:200], "kind": B.kind_for(c.get("labels")),
                              "waits_for": c.get("waits_for"), "at": c.get("at")})
            return cards[:50]
        self.assertEqual(B.due_split(others, busy, origin)[0], before())
        self.assertEqual(before()[0]["kind"], "lab")

    def test_nothing_on_the_lane(self):
        origin, asked = origin_of(set())
        self.assertEqual(B.due_split([card("GS-1", mover="vector")], set(), origin), ([], 0, dict.fromkeys(B.HELD_REASONS, 0)))
        self.assertEqual(asked, [])


@unittest.skipUnless(TB.DSN, "SESSIONS_TEST_DSN is not set")
class DueRoute(TB.Harness):
    """The real route, on the store's own cards (test_builders.Harness makes each as the lab's writers do)."""

    def due(self):
        status, answer = self.lead("GET", "/v1/builders/due")
        self.assertEqual(status, 200, answer)
        return answer

    def test_the_route_counts_what_it_lists_and_what_it_holds(self):
        mine, doctors = self.directed(21), self.filed_by_a_job(21)
        self.stuck("github:42#9021", 9021)                    # an issue with no origin the store can prove
        answer = self.due()
        self.assertEqual({c["card"] for c in answer["start"]}, {mine, doctors})
        self.assertEqual(answer["eligible"], 2)
        self.assertEqual(set(answer["held"]), set(B.HELD_REASONS))
        self.assertGreaterEqual(answer["held"]["not_provable"], 1)
        self.assertGreaterEqual(answer["held"]["tracker_item"], 2, "the roadmap's for:coordinator items, which record no filer")
        self.assertEqual(answer["held"]["builder_open"], 0)
        self.assertEqual(self.lead("POST", "/v1/builders", {"schema": 1, "key": "due-report-mine", "op": "start", "card": mine})[0], 202)
        after = self.due()
        self.assertEqual(([c["card"] for c in after["start"]], after["eligible"], after["held"]["builder_open"]), ([doctors], 1, 1))
        self.assertEqual({k: v for k, v in after["held"].items() if k != "builder_open"},
                         {k: v for k, v in answer["held"].items() if k != "builder_open"}, "nothing else moved")


if __name__ == "__main__":
    unittest.main()
