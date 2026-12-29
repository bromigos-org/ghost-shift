"""The tick's file handoff to the planner, independent of Postgres."""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plan  # noqa: E402
import tickets_tick  # noqa: E402


class RecordedReply(io.BytesIO):
    status = 200


class SignedChoicesInput(unittest.TestCase):
    def test_planner_reads_the_order_and_keys_the_tick_received(self):
        # Recorded 2026-12-15 from the local broker and Postgres-backed store
        # in TheTicksPath.test_the_tick_gets_the_signed_record_unchanged_and_the_keys
        # (sessions/tests/test_signed_order_delivery.py). Only the signature
        # and public key strings are redacted. That test verifies the originals.
        raw = (Path(__file__).with_name("fixtures") / "signed_choices_response.json").read_bytes()
        response = json.loads(raw)
        self.assertEqual(len(response["keys"]), 2)
        (choice,) = response["choices"]
        self.assertEqual(choice["record"]["order"], "stop")
        self.assertTrue(choice["sig"])
        broker = "https://broker.example"

        def replay(request, timeout):
            self.assertEqual(request.full_url, f"{broker}/v1/sessions/choices")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(json.loads(request.data), {"after": 0})
            self.assertEqual(request.get_header("Authorization"), "Bearer offline-fixture")
            return RecordedReply(raw)

        with tempfile.TemporaryDirectory() as directory:
            with (
                mock.patch.object(tickets_tick, "_choice_broker", return_value=broker),
                mock.patch.object(tickets_tick.brokerclient, "identity_token", return_value="offline-fixture"),
                mock.patch.object(tickets_tick.brokerclient, "_open", autospec=True, side_effect=replay),
            ):
                tickets_tick.fetch_choices(directory)
            self.assertEqual(plan.choice_inputs(str(Path(directory) / "trackers.json")),
                             {"choices": response["choices"], "keys": response["keys"]})
