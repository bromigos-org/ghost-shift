"""Expected hand-over updates at the real broker parser boundary."""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "broker"), str(ROOT / "scripts")]

from broker import parse_plane_updates  # noqa: E402
from agentlib import handover, trackers  # noqa: E402

ITEM = "00000000-0000-4000-8000-000000000001"
PROJECT = "00000000-0000-4000-8000-000000000002"
MEMBER = "00000000-0000-4000-8000-000000000003"
WHEN = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)
NOVA = {"kind": "ghost", "id": "nova"}
ORBIT = {"kind": "ghost", "id": "orbit"}


class TrackerHandoverPayloadTest(unittest.TestCase):
    def setUp(self):
        self.record = handover.create(
            "app#12", NOVA, ORBIT, done=["Wrote the parser."],
            learned=["The old input is valid."], left=["Review the fix."],
            work=[{"kind": "pull", "ref": "app#19"}], at=WHEN,
        )
        self.expected = {
            "item": ITEM, "key": "handover/app/12/1", "links": [], "state": "",
            "text": (
                "Hand-over 1 of app#12: ghost nova to ghost orbit, 2026-12-10T09:00:00Z\n"
                "Done:\n- Wrote the parser.\nLearned:\n- The old input is valid.\n"
                "Left:\n- Review the fix.\nWork: pull app#19"
            ),
        }

    def test_plane_payload(self):
        payload = trackers.handover_update("plane", ITEM, PROJECT, self.record, assignee=MEMBER)
        self.assertEqual(payload, dict(self.expected, project=PROJECT, assignee=MEMBER, **{"as": "orbit"}))
        self.assertIsNotNone(parse_plane_updates(json.dumps({"updates": [payload]}).encode()))

    def test_linear_payload(self):
        payload = trackers.handover_update("linear", ITEM, "ENG", self.record, assignee="app")
        self.assertEqual(payload, dict(self.expected, project="ENG", assignee="app"))
        raw = json.dumps({"updates": [payload]}).encode()
        self.assertIsNotNone(parse_plane_updates(raw, team_keys=True))
        self.assertIsNone(parse_plane_updates(raw))

    def test_rebuild_keeps_key_and_next_handover_gets_another(self):
        first = handover.create("ENG-12", NOVA, ORBIT, left=["Review."], at=WHEN)
        second = handover.create("ENG-12", ORBIT, NOVA, done=["Reviewed."], previous=first, at=WHEN)
        payload = trackers.handover_update("linear", ITEM, PROJECT, first)
        self.assertEqual(payload, trackers.handover_update("linear", ITEM, PROJECT, first))
        self.assertNotIn("assignee", payload)
        self.assertEqual(payload["key"], "handover/ENG-12/1")
        followup = trackers.handover_update("linear", ITEM, PROJECT, second)
        self.assertEqual(followup["key"], "handover/ENG-12/2")
        self.assertIn("Work: handover ENG-12/1", followup["text"])

    def test_invalid_destination_is_rejected(self):
        for kind, item, project, assignee in (
            ("github", ITEM, PROJECT, ""),
            ("plane", "app#12", PROJECT, ""),
            ("plane", ITEM, "ENG", ""),
            ("plane", ITEM, PROJECT, "app"),
            ("linear", ITEM, "invalid team", ""),
            ("linear", ITEM, PROJECT, "orbit"),
        ):
            with self.subTest(kind=kind, item=item, project=project, assignee=assignee):
                with self.assertRaises(handover.Invalid):
                    trackers.handover_update(kind, item, project, self.record, assignee=assignee)

    def test_invalid_record_is_rejected(self):
        with self.assertRaises(handover.Invalid):
            trackers.handover_update("plane", ITEM, PROJECT, dict(self.record, seq=2))

    def test_plane_line_recipient_has_no_ghost_author(self):
        record = handover.create("app#12", NOVA, {"kind": "line", "id": "design"}, left=["Review."], at=WHEN)
        payload = trackers.handover_update("plane", ITEM, PROJECT, record)
        self.assertNotIn("as", payload)
        self.assertNotIn("assignee", payload)

    def test_comment_must_be_utf8_encodable(self):
        record = handover.create("app#12", NOVA, ORBIT, left=[chr(0xd800)], at=WHEN)
        with self.assertRaisesRegex(handover.Invalid, "Unicode"):
            trackers.handover_update("linear", ITEM, PROJECT, record)

    def test_oversized_comment_is_rejected_instead_of_truncated(self):
        record = handover.create("app#12", NOVA, ORBIT, done=["a" * 300] * 8,
                                 left=["b" * 300] * 8, at=WHEN)
        with self.assertRaisesRegex(handover.Invalid, "4000"):
            trackers.handover_update("plane", ITEM, PROJECT, record)
