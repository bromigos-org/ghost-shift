"""The store names every ghost from the cast ("Builder · Max"), an old roster id
as its new ghost, and never says "a ghost" (docs/ghosts.md)."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import sessions as store  # noqa: E402

DOT = "\u00b7"


class StoreNames(unittest.TestCase):
    def test_the_stores_name_is_never_a_ghost(self):
        self.assertEqual(store.ghost_name("builder"), f"Builder {DOT} Max")
        self.assertEqual(store.ghost_name("fandroid"), f"Builder {DOT} Max")       # an old id: its new ghost
        self.assertEqual(store.ghost_name("revolver_lynx"), f"Reviewer {DOT} Ruth")
        self.assertEqual(store.ghost_name(None, "review.gate"), "Gatekeeper")
        self.assertNotIn("ghost", store.ghost_name(None).lower())
        self.assertEqual(store.cast_id("koschei"), store.cast()["legacy"]["koschei"])
        self.assertIsNone(store.standing_ghost("line"))
        self.assertIsNone(store.standing_ghost("fleet_task"))
        self.assertEqual(store.standing_ghost("call")["id"], "meeting_host")


    def test_a_tenants_own_lead_name(self):
        """P1-7: the lead (`vector`) reads by its business's own name in that tenant alone."""
        from types import SimpleNamespace
        from unittest import mock
        with mock.patch.object(store.waitwords, "_LEAD_NAMES", {"bromigos": "Sam"}):
            self.assertEqual(store.ghost_name("vector", tenant=SimpleNamespace(slug="bromigos")), f"Lead {DOT} Sam")
            self.assertEqual(store.ghost_name("vector", tenant=SimpleNamespace(slug="northwind")), f"Lead {DOT} VECTOR")
            self.assertEqual(store.ghost_name("vector"), f"Lead {DOT} VECTOR")
            self.assertEqual(store.ghost_name("builder", tenant=SimpleNamespace(slug="bromigos")), f"Builder {DOT} Max")
            self.assertEqual(store._waits("fleet_task", {"lane": "lead", "triage_lane": "lead"}, store.waitwords.lead_words("bromigos"))[0],
                             f"Lead {DOT} Sam is sorting this out")

class OldPosts(unittest.TestCase):
    """A post or event written before the cast reads as the new ghosts; what is stored stays as written."""

    def test_old_callsigns_in_words_read_as_the_new_ghost_where_they_are_a_tag(self):
        max_ = store.ghost_name("builder")
        cases = {
            "@FANDROID I narrowed control#1286 to the parser fix.": f"@{max_} I narrowed control#1286 to the parser fix.",
            "@Governor Voss approved control#1136, low risk.": f"@{store.ghost_name('governor_voss')} approved control#1136, low risk.",
            "@Professor Arc, handing you brodec#634.": f"@{store.ghost_name('professor_arc')}, handing you brodec#634.",
            "@EXO-RONIN I narrowed it.": f"@{store.ghost_name('exo_ronin')} I narrowed it.",
            "Revolver Lynx on the shift.": f"{store.ghost_name('revolver_lynx')} on the shift.",
            "KOSCHEI picked this up: it works on it as app#501.": f"{store.ghost_name('koschei')} picked this up: it works on it as app#501.",
            "question from SIBYL about ACME-7": f"question from {store.ghost_name('sibyl')} about ACME-7",
            # Plain words and addresses stay as they are.
            "Sage advice: the Lynx is a cat.": "Sage advice: the Lynx is a cat.",
            "mail me@FANDROID.example": "mail me@FANDROID.example",
            "": "",
        }
        for old, read in cases.items():
            self.assertEqual(store.legacy_text(old), read, old)
        self.assertIsNone(store.legacy_text(None))

    def test_an_old_event_reads_with_the_cast_ids(self):
        stored = {"type": "ghost.assigned", "actor": {"kind": "ghost", "id": "fandroid"},
                  "payload": {"id": "koschei", "from": "redline", "roster": "public", "assigned_by": "handoff", "identity_version": "a" * 40}}
        read = store.legacy_event(dict(stored))
        self.assertEqual((read["actor"]["id"], read["payload"]["id"], read["payload"]["from"]),
                         (store.cast_id("fandroid"), store.cast_id("koschei"), store.cast_id("redline")))
        self.assertEqual(stored["payload"]["id"], "koschei", "the stored event is not changed")
        verdict = store.legacy_event({"type": "review.verdict", "payload": {"ghost": "tsarina", "note": "@Tsarina approved, low risk."}})
        self.assertEqual(verdict["payload"], {"ghost": "reviewer", "note": f"@{store.ghost_name('tsarina')} approved, low risk."})
        other = store.legacy_event({"type": "schedule.registered", "payload": {"id": "sage"}})
        self.assertEqual(other["payload"]["id"], "sage", "an id that is not a ghost's is left alone")

    def test_every_old_callsign_reads_as_a_ghost_of_the_cast(self):
        import json
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "ghosts", "legacy-callsigns.json"), encoding="utf-8") as handle:
            table = json.load(handle)["callsigns"]
        self.assertGreaterEqual(len(table), 29)
        names = {e["display"] for e in store.cast()["ghosts"].values()}
        for callsign, old in table.items():
            self.assertIn(old, store.cast()["legacy"], callsign)
            self.assertIn(store.legacy_text(f"@{callsign} approved it.")[1:-len(" approved it.")], names, callsign)




if __name__ == "__main__":
    unittest.main()
