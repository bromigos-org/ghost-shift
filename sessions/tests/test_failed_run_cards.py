"""Failed schedule runs in the PostgreSQL-backed Command Center."""

import unittest
from datetime import datetime, timedelta, timezone

import test_overview as overview_tests
import test_sessions as store_tests

from agentlib import schedcatalog


@unittest.skipUnless(store_tests.DSN, "SESSIONS_TEST_DSN is not set")
class FailedRunCards(store_tests.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = store_tests.config
        store_tests.config = overview_tests.overview_config
        try:
            super().setUpClass()
        finally:
            store_tests.config = original

    def append_failed_run(self, schedule_id, **feed_fields):
        now = datetime.now(timezone.utc)
        last_run = schedcatalog._last_run({
            "last_run_at": overview_tests.iso(now - timedelta(hours=1)),
            "last_outcome": "failed",
            "last_words": "The report could not be generated.",
            **feed_fields,
        })
        status, answer = self.post([overview_tests.job(schedule_id, last_run=last_run)])
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)

    def command(self):
        status, answer = self.get("/v1/command")
        self.assertEqual(status, 200, answer)
        return answer

    def test_owner_gets_card_and_existing_choices(self):
        self.append_failed_run("failure-for-owner")
        (item,) = [row for row in self.command()["needs_you"] if row.get("schedule_id") == "failure-for-owner"]
        self.assertEqual(item["kind"], "failed_run")
        card = item.get("card")
        self.assertIsNotNone(card, "the owner-facing failed run needs the standard card")
        self.assertEqual(card["what"], item["title"])
        self.assertTrue(card["why_you"])
        self.assertEqual(card["checked"], "The report could not be generated.")
        self.assertIsNone(card["pick"])
        self.assertEqual(card["choices"], item["ask"]["choices"])
        self.assertEqual([choice["id"] for choice in card["choices"]], ["run_again", "pause_job"])

    def test_coordinator_gets_card_and_system_retry_stays_in_now(self):
        self.append_failed_run("failure-for-coordinator", last_for="coordinator", failures=2)
        self.append_failed_run("failure-for-system", last_for="system", failures=1)
        answer = self.command()
        self.assertTrue({"failure-for-coordinator", "failure-for-system"}.isdisjoint(
            row.get("schedule_id") for row in answer["needs_you"]))
        (retry,) = [row for row in answer["now"] if row.get("schedule_id") == "failure-for-system"]
        self.assertEqual(retry["next_actor"], "schedule")
        self.assertIsNone(retry.get("card"))
        (item,) = [row for row in answer["others"] if row.get("schedule_id") == "failure-for-coordinator"]
        self.assertEqual(item["for"], "coordinator")
        card = item.get("card")
        self.assertIsNotNone(card, "the coordinator's failed run needs the standard card")
        self.assertEqual(card["what"], item["title"])
        self.assertIn("coordinator", card["why_you"])
        self.assertEqual(card["checked"], "The report could not be generated.")
        self.assertIsNone(card["pick"])
        self.assertEqual(card["choices"], [])
