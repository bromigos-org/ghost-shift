"""Live numbers in a job's page (docs/pages.md, "A written document"):
a note's `{{id}}` names a number widget on the same page, and the store refuses a
save that names anything else (sessions/pages.py check_declaration,
`widget_<id>_inline_<name>_is_no_number_on_the_page`).

A job's page file is checked against the same rule before any run sends it, so a
bad file fails here and not on the night's run. Both are held to the store's real
check, loaded from sessions/pages.py."""
import os
import unittest

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import pagefile

from test_pagefile import PAGE, STORE_KEEPS, store_pages, store_screen

MERGED = {"id": "merged", "kind": "number", "title": "Merged this week", "hint": "Pull requests merged in 7 days. Empty when nothing merged.",
          "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"value": "merged"}}
WAITING = PAGE["widgets"][2]            # a number widget, id `waiting`
NEEDS_YOU = PAGE["widgets"][0]          # a list widget, id `needs-you`
NOTE = {"id": "note", "kind": "note", "title": "The week, in words", "hint": "Written by the job's run each week"}


def document(intro_text: str) -> dict:
    return {**PAGE, "layout": "document", "widgets": [
        {"id": "intro", "kind": "note", "title": "This week", "options": {"text": intro_text}},
        NOTE, MERGED, WAITING, NEEDS_YOU]}


# The store's own module, loaded once (each load is a new module, with its own `Invalid`).
STORE = store_pages()


def store_takes(body: dict) -> dict:
    return STORE.check_declaration(body, store_screen().Screen(STORE_KEEPS))


class FixedNote(unittest.TestCase):
    def test_the_file_check_takes_and_refuses_the_words_the_store_does(self):
        # Behaviour, not the pattern: for each text, whether pagefile.check takes the file must be whether the
        # store takes the save it makes (sessions/pages.py check_declaration). Names that are no number on the page
        # (`nope`, `needs-you`, the note `intro`) must be refused by both; words that are no live number to the
        # store ({{Merged}}, a 33-letter name, braces around spaces) must be taken by both, never refused early.
        page_ids = {"merged", "waiting"}
        said = {
            "{{merged}}": True, "**{{merged}}** and *{{waiting}}*": True, "{{merged}}{{waiting}}": True,
            "{{nope}}": False, "{{needs-you}}": False, "{{intro}}": False, "**{{nope}}**": False,
            "{{merged}} and {{" + "a" * 32 + "}}": False,
            "{{Merged}}": True, "{{" + "a" * 33 + "}}": True, "{{2merged}}": True, "{{ merged }}": True,
            "{merged}": True, "{{mer ged}}": True, "{{}}": True, "{{merged.value}}": True,
        }
        for text, taken in said.items():
            with self.subTest(text=text):
                try:
                    page = pagefile.check(document("Words: " + text), "week-in-words")
                    file_takes = True
                except pagefile.PageFileError:
                    file_takes = False
                try:
                    # The file's run body when the file is taken; else the same page as a save (the model's note filled in).
                    raw = document("Words: " + text)
                    raw["widgets"] = [dict(w, options={"text": "A quiet week."}) if w["id"] == pagefile.NOTE_ID else w for w in raw["widgets"]]
                    store_takes(pagefile.save_body(page, "week-in-words", "A quiet week.", "week-in-words-1-1", "this run") if file_takes
                                else raw)
                    store_took = True
                except STORE.Invalid as invalid:
                    self.assertRegex(invalid.reason, r"^widget_intro_inline_.+_is_no_number_on_the_page$")
                    store_took = False
                self.assertEqual((file_takes, store_took), (taken, taken))
        self.assertEqual(page_ids, {w["id"] for w in document("x")["widgets"] if w["kind"] == "number"})

    def test_a_fixed_note_with_live_numbers_is_sent_and_the_store_takes_it(self):
        page = pagefile.check(document("We merged **{{merged}}** pull requests; {{waiting}} wait on you."), "week-in-words")
        self.assertEqual(page["layout"], "document")
        body = pagefile.save_body(page, "week-in-words", "A quiet week.", "week-in-words-1-1", "this run")
        declaration = store_takes(body)
        intro = next(w for w in declaration["widgets"] if w["id"] == "intro")
        self.assertEqual(STORE.INLINE_RE.findall(intro["options"]["text"]), ["merged", "waiting"])

    def test_a_fixed_note_naming_no_number_on_the_page_refuses_the_file(self):
        for name in ("nope", "needs-you", "intro"):
            with self.subTest(name=name), self.assertRaises(pagefile.PageFileError) as caught:
                pagefile.check(document("Look: {{" + name + "}}."), "week-in-words")
            self.assertIn("{{" + name + "}}", str(caught.exception))
            self.assertIn("number widget", str(caught.exception))
            # The store would refuse the same words for the same reason.
            with self.assertRaises(STORE.Invalid) as refused:
                store_takes({**document("x"), "widgets": [{"id": "intro", "kind": "note", "title": "T", "options": {"text": "{{" + name + "}}"}},
                                                         MERGED, WAITING, NEEDS_YOU]})
            self.assertEqual(refused.exception.reason, f"widget_intro_inline_{name}_is_no_number_on_the_page")


if __name__ == "__main__":
    unittest.main()
