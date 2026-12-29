"""The desk's `attach` tool schema (desk/desk_mcp.py) checked with jsonschema,
as the MCP SDK checks a tool call's arguments against `inputSchema` before
the desk sees them: what it took before meeting links still holds (a page
and an item heard are required), and a meeting link has exactly one form."""

from __future__ import annotations

import os
import sys
import unittest

import jsonschema

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import desk_mcp  # noqa: E402

PAGE = "pg_" + "a" * 26
FILE = "file:1AbCdEfGhIjKlMnOp_q-r"
MEETING = "calendar/abcde12345_20261224@2026-12-24T17:00Z"
SCHEMA = next(t for t in desk_mcp.TOOLS if t["name"] == "attach")["inputSchema"]


def takes(args: dict) -> bool:
    try:
        jsonschema.validate(args, SCHEMA)
    except jsonschema.ValidationError:
        return False
    return True


class AttachSchema(unittest.TestCase):
    def test_takes_an_item_heard_on_a_page_as_before(self):
        self.assertTrue(takes({"page": PAGE, "item": "live/900.1/4"}))

    def test_takes_a_page_or_a_file_as_a_meetings_agenda_or_outcome(self):
        for page in (PAGE, FILE):
            for role in ("agenda", "outcome"):
                self.assertTrue(takes({"page": page, "item": MEETING, "role": role}), (page, role))

    def test_refuses_what_the_old_schema_refused(self):
        for args in ({}, {"page": PAGE}, {"item": "live/900.1/4"}, {"page": "pg_short", "item": "live/900.1/4"},
                     {"page": PAGE, "item": "desk/900.1/1"}, {"page": PAGE, "item": "live/900.1/4", "extra": "x"}):
            self.assertFalse(takes(args), args)

    def test_refuses_a_meeting_link_without_a_page_or_with_a_second_item(self):
        for args in ({"item": MEETING, "role": "agenda"}, {"page": PAGE, "item": MEETING, "meeting": MEETING, "role": "agenda"},
                     {"page": PAGE, "item": MEETING, "role": "discusses"}, {"page": "file:short", "item": MEETING, "role": "agenda"},
                     {"page": PAGE, "item": "calendar/x@2026-12-24T17:00Z", "role": "agenda"}):
            self.assertFalse(takes(args), args)


if __name__ == "__main__":
    unittest.main()
