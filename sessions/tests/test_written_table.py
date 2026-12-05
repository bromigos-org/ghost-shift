"""A written table (docs/pages.md, "Free-form"): a table whose columns and
rows are carried in its options, built by a job's code, with no source. The
store checks it like every free text, and the sealed copy draws it."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import pages as P  # noqa: E402
import sealed  # noqa: E402

TABLE = {"id": "requests", "kind": "table", "title": "Every request", "size": "large",
         "options": {"columns": ["Asked", "Request", "Tickets", "State"],
                     "rows": [["2026-12-02", "add X11 support for the OS.", "ACME-1119", "ticketed"], ["2026-12-01", "lighter themes", "ACME-1118", "live"]]}}


def check(widget):
    return P.check_widget(widget, lambda text: text)


class WrittenTable(unittest.TestCase):
    def test_a_table_may_carry_its_rows_instead_of_a_source(self):
        out = check(TABLE)
        self.assertNotIn("source", out)
        self.assertEqual(out["options"]["columns"], ["Asked", "Request", "Tickets", "State"])
        self.assertEqual(out["options"]["rows"][0][1], "add X11 support for the OS.")
        self.assertEqual(check(dict(TABLE, options={"columns": ["A"], "rows": []}))["options"]["rows"], [])
        self.assertEqual(check(dict(TABLE, options={"columns": ["A", "B"], "rows": [[None, 3]]}))["options"]["rows"], [[None, 3]])

    def test_it_is_held_to_the_rules(self):
        bad = [
            dict(TABLE, options={"columns": ["A"]}),                                        # no rows: needs a source
            dict(TABLE, options={"columns": [], "rows": []}),
            dict(TABLE, options={"columns": [str(n) for n in range(9)], "rows": []}),
            dict(TABLE, options={"columns": ["A"], "rows": [["x"]] * 201}),
            dict(TABLE, options={"columns": ["A", "B"], "rows": [["only one"]]}),
            dict(TABLE, options={"columns": ["A"], "rows": [["x" * 301]]}),
            dict(TABLE, options={"columns": ["A"], "rows": [[{"nested": 1}]]}),
            dict(TABLE, options={"columns": ["A"], "rows": [["x"]], "text": "a note"}),
            {"id": "c", "kind": "checklist", "title": "C", "options": {"columns": ["A"], "rows": []}},  # rows only on a table
        ]
        for widget in bad:
            with self.subTest(widget=str(widget)[:80]), self.assertRaises(P.Invalid):
                check(widget)
        with self.assertRaises(P.Invalid):
            check({"id": "t", "kind": "table", "title": "T"})                              # a table with neither still needs a source

    def test_its_words_are_screened_like_every_free_text(self):
        out = P.check_widget(dict(TABLE, options={"columns": ["Who"], "rows": [["Call Sarah Lopez"]]}), lambda text: text.replace("Sarah Lopez", "[name taken out]"))
        self.assertEqual(out["options"]["rows"], [["Call [name taken out]"]])

    def test_a_declaration_with_one_checks(self):
        declaration = P.check_declaration({"title": "What you asked for", "widgets": [TABLE]}, lambda text: text)
        self.assertEqual(len(declaration["widgets"][0]["options"]["rows"]), 2)

    def test_the_sealed_copy_draws_it(self):
        html = sealed._widget(check(TABLE), set())
        self.assertIn("<th>Request</th>", html)
        self.assertIn("<td>add X11 support for the OS.</td>", html)
        self.assertNotIn("No reading then", html)


if __name__ == "__main__":
    unittest.main()
