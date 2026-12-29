"""Offline coverage for the declaration merge used by the dossier store."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sessions"))
import pages  # noqa: E402


def note(wid, text):
    return {"id": wid, "kind": "note", "options": {"text": text}}


class DossierPanels(unittest.TestCase):
    def test_repeated_rebuild_keeps_a_persons_note(self):
        original = {"widgets": [note("plan", "Initial"), note("night", "One")]}
        edited = {"widgets": [note("plan", "My plan"), note("night", "One")]}
        rebuild = {"widgets": [note("plan", "Generated"), note("night", "Two")]}
        saved, kept, _ = pages.merge_versions(
            [(original, {"kind": "ghost"}), (edited, {"kind": "person"})], rebuild, "ghost"
        )
        self.assertEqual(kept, ["plan"])
        again = {"widgets": [note("plan", "Generated again"), note("night", "Three")]}
        merged, kept, _ = pages.merge_versions(
            [(saved, {"kind": "ghost"})], again, "ghost", baseline=rebuild, protected={"plan"}
        )
        self.assertEqual(merged["widgets"], [note("plan", "My plan"), note("night", "Three")])
        self.assertEqual(kept, ["plan"])


    def test_rebuild_compares_against_its_own_previous_input(self):
        earlier = {"widgets": [note("other", "Old"), note("night", "One")]}
        saved = {"widgets": [note("other", "Another author"), note("night", "One")]}
        incoming = {"widgets": [note("other", "Old"), note("night", "Two")]}
        actual, kept, clashes = pages.merge_versions(
            [(saved, {"kind": "ghost"})], incoming, "ghost", baseline=earlier
        )
        self.assertEqual(actual["widgets"], [note("other", "Another author"), note("night", "Two")])
        self.assertEqual((kept, clashes), ([], []))

    def test_panel_versions_advance_for_content_and_survive_removal(self):
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        initial = {"widgets": [note("plan", "Initial"), note("night", "One")]}
        edited = {"widgets": [note("night", "One"), note("plan", "My plan")], "title": "A new title"}
        first = pages.advance_panel_revisions({}, {}, initial, "ghost", now)
        second = pages.advance_panel_revisions(first, initial, edited, "person", now)
        self.assertEqual(second["night"], first["night"])
        self.assertEqual(second["plan"], {"number": 2, "by": "person", "at": first["plan"]["at"]})
        removed = {"widgets": [note("night", "One")]}
        third = pages.advance_panel_revisions(second, edited, removed, "person", now)
        fourth = pages.advance_panel_revisions(third, removed, edited, "person", now)
        self.assertEqual(fourth["plan"]["number"], 4)
        self.assertEqual(fourth["night"]["number"], 1)
