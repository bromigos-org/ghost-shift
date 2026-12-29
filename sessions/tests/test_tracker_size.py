"""A ticket's size on its tracker card (ticket 367; tracker.md, "Size";
sessions/tracker.py `size_of`): S, M, L or XL from the item's one `size:`
label, which the index already carries (the tick puts it on in Plane in place
of an estimate Plane drops, tests/test_size_label.py). No field of its own in
the event, so a store and a tick of different ages agree: the event the store
takes is the one it took before."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import tracker as K  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_tracker import item  # noqa: E402


def card(**more) -> dict:
    return K._card("bromigos", {**item(**more)["payload"], "session_id": None}, {})


class Size(unittest.TestCase):
    def test_the_store_takes_the_label_and_the_card_says_the_size(self):
        tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        relay = S.Writer("broker", "relay", "/w", ("bromigos",))
        for size in K.SIZES:
            raw = item(labels=["repo:app", f"size:{size}"])
            S.check_event(raw, tenant, relay)
            self.assertEqual(card(labels=["repo:app", f"size:{size}"])["size"], size)
        with self.assertRaises(S.Invalid):
            S.check_event(item(size="M"), tenant, relay)        # never a field of the event: the label is the record

    def test_no_size_or_two_says_none(self):
        self.assertIsNone(card()["size"])
        self.assertIsNone(card(labels=["repo:app"])["size"])
        self.assertIsNone(card(labels=["size:S", "size:L"])["size"], "two sizes: not a guess between them")
        self.assertIsNone(card(labels=["size:XXL", "sizes:M"])["size"], "only the scale")
        self.assertEqual(card(labels=["Size:m"])["size"], "M", "a person's spelling")

    def test_a_filed_size_reaches_the_card_on_one_scale(self):
        """What a ghost or a scheduled job files goes the way the planner
        sends it: held to Plane's catalog as the broker serves it (its
        `estimates` always [], broker.py `_estimates`; docs/tickets.md, "The
        tracker's catalog"), built into an item, through the tick's Plane create
        step and back through the index. Each size of the scale comes out on
        the card and in the lead's worth as the same size; one off the scale
        makes no label and no size on the card."""
        from types import SimpleNamespace
        from agentlib import planner, ticketshape, trackercatalog, trackeritems, worth
        plane = {"modules": [], "cycles": [], "labels": [{"name": "repo:app", "about": ""}], "estimates": [], "refs": []}
        document = {"projects": [{"identifier": "BROMI", "catalog": plane}]}
        ticket = {"title": "Parser drops the last line of a file", "why": "parse() stops one line early.",
                  "acceptance": "A test parses a file without a final newline.", "kind": "fix", "repo": "app", "size": 30,
                  "evidence": ["src/parser.py:41"], "labels": ["repo:app"]}
        key = "lead/" + "a" * 32

        def ghost(said):
            made, why, _ = ticketshape.check({**ticket, "estimate": said})
            self.assertEqual(why, "", said)
            made, _ = ticketshape.apply_catalog(made, trackercatalog.flat(trackercatalog.shape(plane), []))
            return made["labels"], trackeritems.fields_of(made)

        def scheduled(said):
            # The planner's own hold (planner.py `hold_to_catalog`), on what it reads.
            held = SimpleNamespace(docs={"plane": document}, tracker_notes=[])
            return planner._Planner.hold_to_catalog(held, "plane", "BROMI", key, ["repo:app"], {"estimate": said})

        for route in (ghost, scheduled):
            kept = []
            for said in ("S", "M", "L", "XL", "XXL", "XS", "m", "8"):
                labels, fields = route(said)
                made = trackeritems.item(key, "BROMI", ticket["title"], ticket["why"], labels, fields=fields)
                self.assertIsNotNone(made, f"{route.__name__} {said}")
                sent = trackeritems.sized(made, "plane")
                on_card = card(labels=sent["labels"])["size"]
                if fields.get("estimate"):
                    kept.append(fields["estimate"])
                    self.assertNotIn("estimate", sent.get("fields") or {}, f"{route.__name__} {said}: Plane would drop it")
                    self.assertEqual(on_card, fields["estimate"], f"{route.__name__} {said}")
                    self.assertEqual(worth.facts_in(sent["labels"]).size, fields["estimate"], f"{route.__name__} {said}")
                    self.assertIn(fields["estimate"], worth.SIZE, f"{route.__name__} {said}")
                else:
                    self.assertEqual(sent["labels"], ["repo:app"], f"{route.__name__} {said}: off the scale, no label")
                    self.assertIsNone(on_card, f"{route.__name__} {said}")
            self.assertEqual(kept, ["S", "M", "L", "XL"], f"{route.__name__}: the whole scale survives Plane's empty catalog, and nothing else")


if __name__ == "__main__":
    unittest.main()
