"""Dossier titles stay out of schedule catalog and run output."""

import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fake_github as fg

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "sessions")]

import session_tick
import sessions
from sessions import overview as catalog, schedboard as board

DOSSIER = "Draft acquisition plans"
FILED = [{"kind": "ticket", "title": "Fix the parser"}, {"kind": "page", "title": DOSSIER},
         {"kind": "digest", "title": "Weekly digest"}]
NOW = fg.NOW


class ScheduleDossierTitles(unittest.TestCase):
    def test_tick_catalog_does_not_copy_the_dossier_title(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "schedules").mkdir()
            (root / "pages").mkdir()
            (root / "schedules" / "research.md").write_text(
                "---\nname: Weekly research\nwhen: daily 07:00\ntools: [github-read]\nmay_file: 0\npage: true\n---\n"
                "Write the latest findings and the evidence for each of them.\n", encoding="utf-8")
            # Minimal Dossier accepted by scripts/agentlib/pagefile.py:check.
            page = {
                "schema": 1,
                "title": DOSSIER,
                "widgets": [{"id": "note", "kind": "note", "title": "Research findings"}],
            }
            (root / "pages" / "research.json").write_text(json.dumps(page), encoding="utf-8")
            # Use the production file reader and schema to ensure the fixture is accepted.
            self.assertEqual(session_tick.pagefile.load(directory, "research")["title"], DOSSIER)
            reader = SimpleNamespace(cfg=fg.cfg(), now=NOW, warnings=[])
            feed = {"schedules": [{"id": "research", "last_run_at": catalog.iso(NOW), "last_outcome": "success"}]}
            with patch.object(session_tick.config, "repo_root", return_value=directory):
                (event,) = session_tick.catalog(reader, "acme", feed, None, [])
        self.assertNotIn(DOSSIER, json.dumps(event))
        self.assertTrue(event["payload"]["page"])
        self.assertEqual(event["payload"]["last_run"]["filed"], [{"kind": "page", "title": "Dossier"}])

    def test_historical_dossier_title_is_hidden_in_schedule_reads(self):
        definition = {"id": "research", "title": "Weekly research", "page": True, "page_title": DOSSIER}
        last = {"at": catalog.iso(NOW), "result": "filed", "filed": FILED}
        persisted = ("research", "session", definition, True, None, last, NOW, NOW, None)
        company = board.Company.__new__(board.Company)
        company.tenant = SimpleNamespace(slug="acme")
        company.now, company.since = NOW, NOW - timedelta(hours=1)
        company.run_now, company.history = {}, {}
        company.runs = {"research": [{"at": NOW, "result": "filed", "words": None, "tickets": 1,
                                      "detail": {"filed": FILED}, "url": None, "digest_url": None}]}
        row = board._row(company, persisted, NOW, None, None, "member", company.since)
        summary = catalog._schedule("acme", persisted, NOW)
        event = sessions.legacy_event({"type": "schedule.registered", "payload": {**definition, "last_run": last}})
        self.assertNotIn(DOSSIER, json.dumps([row, summary, event]))
        self.assertEqual(row["page"], {"id": "research", "name": "Dossier"})
        expected = [FILED[0], {"kind": "page", "title": "Dossier"}, FILED[2]]
        self.assertEqual(row["latest"]["filed"], expected)
        self.assertEqual(summary["last_run"]["filed"], expected)
        self.assertEqual(event["payload"]["last_run"]["filed"], expected)
        self.assertEqual(last["filed"][1]["title"], DOSSIER)
