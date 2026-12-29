"""Check the weekly findings configuration through the scheduler and page loader."""

import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from test_pagefile import store_pages, store_screen
from test_research_pages import NOT_HERE, RESEARCH, ROOT, THIS_BUSINESS
from agentlib import pagefile, schedules


@unittest.skipUnless(THIS_BUSINESS, NOT_HERE)
class WeeklyResearchFindings(unittest.TestCase):
    def setUp(self):
        catalog = {job.id: job for job in schedules.load_all(f"{ROOT}/schedules")}
        self.job = catalog["weekly-research-findings"]

    def test_weekly_slot(self):
        zone = ZoneInfo("America/Los_Angeles")
        monday = datetime(2026, 12, 21, tzinfo=zone)
        slots = schedules.slots_between(self.job, monday, monday + timedelta(days=7), zone)
        self.assertEqual(len(slots), 1)

    def test_reads_only_scout_digests_without_web_or_ticket_writes(self):
        self.assertEqual(set(self.job.control_digests), set(RESEARCH))
        self.assertEqual(self.job.tools, ("github-read",))
        self.assertTrue(self.job.no_public)
        self.assertFalse(self.job.skip_unchanged)
        self.assertEqual(self.job.may_file, 0)

    def test_publishes_a_members_dossier(self):
        self.assertTrue(self.job.page)
        self.assertEqual(self.job.page_audience, "members")
        page = pagefile.load(ROOT, self.job.id)
        self.assertEqual(page["title"], self.job.name)
        self.assertEqual([(widget["id"], widget["kind"]) for widget in page["widgets"]],
                         [("note", "note")])

        note = "### Sources verified fixed\nNone verified this week."
        answer = f"Weekly digest.\n\n## For the page\n{note}"
        declaration = pagefile.save_body(
            page, self.job.id, pagefile.note_of(answer, schedules.markdown_section),
            "weekly-research-example", "Weekly publication", audience=self.job.page_audience,
        )
        store_pages().check_declaration(declaration, store_screen().Screen(()))
        self.assertEqual(declaration["widgets"][0]["options"]["text"], note)
