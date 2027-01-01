"""The scheduled founders' page uses a standing agenda as its note."""

import json
import os
import re
import unittest

from test_pagefile import ROOT, STORE_KEEPS, store_pages, store_screen
from agentlib import pagefile, schedules
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "founders_agenda")


class FoundersAgenda(unittest.TestCase):
    def test_fixed_note_is_explicit_and_checked(self):
        widget = {"id": "note", "kind": "note", "title": "Agenda", "options": {"text": "Standing agenda."}}
        page = {"schema": 1, "title": "Agenda", "widgets": [widget]}
        padded = dict(widget, options={"text": "  Standing agenda.\n"})
        checked = pagefile.check(dict(page, generated_note=False, widgets=[padded]), "agenda")
        self.assertEqual(checked["widgets"], [widget])
        with self.assertRaises(pagefile.PageFileError):
            pagefile.check(page, "agenda")
        generated = pagefile.check(dict(page, widgets=[dict(widget, options={"text": None})]), "agenda")
        body = pagefile.save_body(generated, "agenda", "Generated excerpt.", "agenda-1-1", "This run")
        self.assertEqual(body["widgets"][0]["options"]["text"], "Generated excerpt.")
        with self.assertRaises(pagefile.PageFileError):
            pagefile.check(dict(page, generated_note="false"), "agenda")
        for widgets in (
            [dict(widget, options={})],
            [dict(widget, options={"text": " "})],
            [dict(widget, source={"name": "store.work"})],
        ):
            with self.subTest(widgets=widgets), self.assertRaises(pagefile.PageFileError):
                pagefile.check(dict(page, generated_note=False, widgets=widgets), "agenda")

    def test_founders_brief_saves_the_pinned_agenda_without_generated_text(self):
        job = schedules.load_one(os.path.join(FIXTURE, "schedules"), "founders-brief")
        self.assertTrue(job.page)
        self.assertTrue(job.citations)
        page = pagefile.load(FIXTURE, job.id)
        screen = store_screen().Screen(STORE_KEEPS)
        answer = "## For the page\nGenerated meeting notes."
        excerpt = pagefile.note_of(answer, schedules.markdown_section)
        for note in ("", excerpt):
            with self.subTest(note=note):
                body = pagefile.save_body(page, job.id, note, "founders-brief-1-1", "This run")
                saved = store_pages().check_save(dict(body, by="ghost"), screen, writer=True)
                self.assertTrue(body["pinned"])
                self.assertNotIn(excerpt, json.dumps(body))
                (agenda,) = [widget for widget in saved["declaration"]["widgets"] if widget["kind"] == "note"]
                agenda_text = agenda["options"]["text"]
                self.assertEqual(re.findall(r"^\d\. \*\*(.+?)\*\*", agenda_text, re.M), [
                    "Last call's items", "New since the last call", "Existing findings",
                    "Agenda", "Decisions needed", "Suggested, not agreed",
                ])
                with open(os.path.join(FIXTURE, "docs", "meetings.md"), encoding="utf-8") as handle:
                    (digest_url,) = re.findall(r"\[Founders brief digest list\]\(([^)]+)\)", handle.read())
                self.assertIn(digest_url, agenda_text)
