"""A cell edit on a written table, through the store's own save route (control#4400).

A ghost writes a table on a Dossier; a member edits one cell. An edit from the current version saves
as the next version. An edit the member began before the ghost inserted, replaced or reordered rows
names its cell by an old place, so the store answers 409 `stale_version` and the page keeps its version
and its rows. A ghost's stale edit after a member's row change gives way: no new version, the table as
the member left it. The pure merge is tests/test_table_stale_edits.py. Needs a Postgres
(SESSIONS_TEST_DSN).
"""

from __future__ import annotations

import copy
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_pages as TP  # noqa: E402

COLUMNS = ["Task", "Owner", "State"]
ROWS = [["Draft the brief", "Ghost", "open"], ["Book the call", "Member", "open"], ["Send the deck", "Ghost", "done"]]
CHANGES = {
    "insertion": [["Hire the editor", "Ghost", "open"]] + ROWS,
    "replacement": [ROWS[0], ["Cancel the call", "Ghost", "dropped"], ROWS[2]],
    "reorder": [ROWS[2], ROWS[0], ROWS[1]],
}


def table(rows):
    return {"id": "work", "kind": "table", "title": "The work", "size": "wide", "options": {"columns": list(COLUMNS), "rows": copy.deepcopy(rows)}}


def note(text):
    return {"id": "plan", "kind": "note", "title": "Plan", "options": {"text": text}}


def edited(rows, row, column, value):
    rows = copy.deepcopy(rows)
    rows[row][column] = value
    return rows


@unittest.skipUnless(TP.DSN, "SESSIONS_TEST_DSN is not set")
class TableEdits(TP.PagesTest):
    """On test_pages' company; only the tests below run here (load_tests)."""

    def ghost_save(self, key, rows, run, name, base=None):
        body = {"schema": 1, "key": key, "name": name, "title": "The work", "by": "ghost", "because": "a test page",
                "widgets": [table(rows), note("The plan.")]}
        if base is not None:
            body["base"] = base
        return self.writer_call("/v1/ghost/page", body, run=run, as_="ghost")

    def member_save(self, n, pid, base, rows):
        return self.send("POST", "/v1/t/bromigos/pages", {"schema": 1, "key": TP.key(n), "page": pid, "base": base, "title": "The work",
                                                          "widgets": [table(rows), note("The plan.")], "why": "Edited a cell"}, sub=TP.MEMBER)

    def table_now(self, pid):
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{pid}", scp=TP.READ)
        self.assertEqual(status, 200, page)
        status, latest = self.send("GET", f"/v1/t/bromigos/pages/{pid}/versions/{page['page']['version']}", scp=TP.READ)
        self.assertEqual(status, 200, latest)
        work = {w["id"]: w for w in latest["declaration"]["widgets"]}["work"]
        return page["page"]["version"], work["options"]["rows"]

    def test_a_current_cell_edit_saves(self):
        status, made = self.ghost_save("tbl-1", ROWS, "4400.1", "table-current")
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        status, saved = self.member_save(44001, pid, 1, edited(ROWS, 1, 2, "done"))
        self.assertEqual((status, saved.get("version")), (200, 2), saved)
        self.assertEqual(self.table_now(pid), (2, edited(ROWS, 1, 2, "done")))

    def test_a_members_stale_cell_edit_is_refused(self):
        for n, (what, rows) in enumerate(CHANGES.items()):
            with self.subTest(after=what):
                name = f"table-stale-{what}"
                status, made = self.ghost_save(f"tbl-s{n}a", ROWS, f"4401.{n + 1}", name)
                self.assertEqual(status, 200, made)
                pid = made["page_id"]
                # The ghost changes the rows (version 2) while the member is still on version 1.
                status, changed = self.ghost_save(f"tbl-s{n}b", rows, f"4401.{n + 1}", name)
                self.assertEqual((status, changed.get("version")), (200, 2), changed)
                status, said = self.member_save(44010 + n, pid, 1, edited(ROWS, 1, 2, "done"))
                self.assertEqual((status, said.get("error", {}).get("code")), (409, "stale_version"), said)
                self.assertEqual(said.get("widgets"), ["work"], said)
                self.assertEqual(self.table_now(pid), (2, rows), f"after a row {what}, the table is as the ghost left it")
                # From the version it now reads, the member's edit saves.
                status, saved = self.member_save(44020 + n, pid, 2, edited(rows, 0, 2, "blocked"))
                self.assertEqual((status, saved.get("version")), (200, 3), saved)
                self.assertEqual(self.table_now(pid), (3, edited(rows, 0, 2, "blocked")))

    def test_a_ghosts_stale_cell_edit_gives_way(self):
        for n, (what, rows) in enumerate(CHANGES.items()):
            with self.subTest(after=what):
                name = f"table-ghost-{what}"
                status, made = self.ghost_save(f"tbl-g{n}a", ROWS, f"4402.{n + 1}", name)
                self.assertEqual(status, 200, made)
                pid = made["page_id"]
                status, saved = self.member_save(44030 + n, pid, 1, rows)
                self.assertEqual((status, saved.get("version")), (200, 2), saved)
                # The ghost's edit, begun on version 1, names its cell by an old place.
                status, said = self.ghost_save(f"tbl-g{n}b", edited(ROWS, 2, 2, "open"), f"4402.{n + 1}", name, base=1)
                self.assertEqual(status, 200, said)
                self.assertEqual((said.get("status"), said.get("kept")), ("unchanged", ["work"]), said)
                self.assertEqual(self.table_now(pid), (2, rows), f"after a row {what}, the table is as the member left it")


def load_tests(loader, tests, pattern):
    """This file's own tests, not the page tests it builds on (those run in test_pages)."""
    suite = unittest.TestSuite()
    suite.addTests(TableEdits(name) for name in sorted(n for n in vars(TableEdits) if n.startswith("test_")))
    return suite


if __name__ == "__main__":
    unittest.main()
