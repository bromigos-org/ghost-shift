"""A cell edit on a written table lands only on the table it was made on (control#4400).

A written table's rows have no ids: a cell is its row's place and its column. So a save made from an
older version, after someone else inserted, replaced or reordered rows, cannot be laid onto the latest
table: its cell would land on another row. Such a save is refused (a person's is a clash, the store's
409 `stale_version`; VECTOR's or a ghost's gives way, as it does on any widget), and the table stays as
it is. A save from the current version lands. Notes keep "a person's change stands over a ghost's"
(tests/test_dossier_panels.py). The store's own route is held to the same in
sessions/tests/test_table_stale_saves.py.
"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sessions"))
import pages  # noqa: E402

COLUMNS = ["Task", "Owner", "State"]
ROWS = [["Draft the brief", "Ghost", "open"], ["Book the call", "Member", "open"], ["Send the deck", "Ghost", "done"]]


def table(rows, wid="work"):
    return {"id": wid, "kind": "table", "title": "The work", "options": {"columns": list(COLUMNS), "rows": copy.deepcopy(rows)}}


def note(text):
    return {"id": "plan", "kind": "note", "options": {"text": text}}


def page(rows, text="The plan."):
    return {"title": "Work", "widgets": [table(rows), note(text)]}


def edit_cell(declaration, row, column, value):
    """What a client sends: the page it read, one cell changed by its place."""
    out = copy.deepcopy(declaration)
    out["widgets"][0]["options"]["rows"][row][column] = value
    return out


# What someone else did to the table since the editor read it.
INSERTED = [["Hire the editor", "Ghost", "open"]] + ROWS
REPLACED = [ROWS[0], ["Cancel the call", "Ghost", "dropped"], ROWS[2]]
REORDERED = [ROWS[2], ROWS[0], ROWS[1]]
CHANGES = {"insertion": INSERTED, "replacement": REPLACED, "reorder": REORDERED}


class CellEdits(unittest.TestCase):
    def test_a_current_cell_edit_lands(self):
        # The pure merge: nobody changed the table since the editor's base, so its cell lands where it was made.
        base = page(ROWS)
        mine = edit_cell(base, 1, 2, "done")
        for saver in ("person", "ghost"):
            with self.subTest(saver=saver):
                merged, kept, clash = pages.merge_versions([(base, {"kind": "ghost"})], mine, saver)
                self.assertEqual((kept, clash), ([], []))
                self.assertEqual(merged["widgets"][0]["options"]["rows"][1], ["Book the call", "Member", "done"])
        # After a change, an edit made on the new version (its base is the latest) lands too.
        for what, rows in CHANGES.items():
            with self.subTest(after=what):
                latest = page(rows)
                merged, kept, clash = pages.merge_versions([(latest, {"kind": "ghost"})], edit_cell(latest, 0, 1, "Member"), "person")
                self.assertEqual((kept, clash), ([], []))
                self.assertEqual(merged["widgets"][0]["options"]["rows"][0][1], "Member")
                self.assertEqual(merged["widgets"][0]["options"]["rows"][1:], rows[1:])

    def test_a_persons_stale_edit_is_refused_and_the_table_unchanged(self):
        base = page(ROWS)
        for what, rows in CHANGES.items():
            with self.subTest(after=what):
                latest = page(rows)
                mine = edit_cell(base, 1, 2, "done")          # "Book the call" is done, by its old place
                merged, kept, clash = pages.merge_versions([(base, {"kind": "person"}), (latest, {"kind": "ghost"})], mine, "person")
                self.assertEqual(clash, ["work"], f"a stale cell edit after a row {what} is a clash")
                self.assertEqual(kept, [])
                self.assertEqual(merged["widgets"][0], latest["widgets"][0], "the table is left as it is")

    def test_a_persons_stale_edit_after_another_persons_change_is_refused(self):
        base = page(ROWS)
        for what, rows in CHANGES.items():
            with self.subTest(after=what):
                latest = page(rows)
                merged, _, clash = pages.merge_versions([(base, {"kind": "ghost"}), (latest, {"kind": "person"})], edit_cell(base, 0, 2, "done"), "person")
                self.assertEqual(clash, ["work"])
                self.assertEqual(merged["widgets"][0], latest["widgets"][0])

    def test_a_ghosts_stale_edit_gives_way(self):
        base = page(ROWS)
        for what, rows in CHANGES.items():
            for by in ("person", "ghost", "vector"):
                with self.subTest(after=what, by=by):
                    latest = page(rows)
                    merged, kept, clash = pages.merge_versions([(base, {"kind": "ghost"}), (latest, {"kind": by})], edit_cell(base, 2, 2, "open"), "ghost")
                    self.assertEqual((kept, clash), (["work"], []))
                    self.assertEqual(merged["widgets"][0], latest["widgets"][0], "the table is left as it is")

    def test_the_rest_of_a_stale_save_is_refused_with_it(self):
        # The store refuses the whole save on a clash; the merge still says which widget clashed, not the note.
        base = page(ROWS)
        mine = edit_cell(base, 1, 2, "done")
        mine["widgets"][1] = note("My plan.")
        _, _, clash = pages.merge_versions([(base, {"kind": "person"}), (page(INSERTED), {"kind": "ghost"})], mine, "person")
        self.assertEqual(clash, ["work"])

    def test_a_note_still_stands_over_a_ghosts(self):
        base = page(ROWS, "The plan.")
        latest = page(ROWS, "The ghost's plan.")
        mine = copy.deepcopy(base)
        mine["widgets"][1] = note("My plan.")
        merged, kept, clash = pages.merge_versions([(base, {"kind": "person"}), (latest, {"kind": "ghost"})], mine, "person")
        self.assertEqual((kept, clash), ([], []))
        self.assertEqual(merged["widgets"][1], note("My plan."))

    def test_a_table_read_from_a_source_keeps_the_old_rule(self):
        # Only a written table carries rows a cell edit is placed in; a table over a source is changed as a whole.
        def sourced(columns):
            return {"id": "work", "kind": "table", "title": "Work", "source": {"name": "admin.people"}, "map": {"select": "rows", "columns": columns}}
        base, latest = {"widgets": [sourced(["name"])]}, {"widgets": [sourced(["name", "role"])]}
        mine = {"widgets": [sourced(["role"])]}
        merged, kept, clash = pages.merge_versions([(base, {"kind": "person"}), (latest, {"kind": "ghost"})], mine, "person")
        self.assertEqual((kept, clash), ([], []))
        self.assertEqual(merged["widgets"][0], sourced(["role"]))


if __name__ == "__main__":
    unittest.main()
