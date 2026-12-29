"""What Plan takes of the lab's word on the shell sets' places
(docs/how-it-works.md, "Which shell set"): five minutes at most, whole numbers,
and otherwise nothing, so that business.yml's numbers count."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import plan as plan_step

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)


class Input(unittest.TestCase):
    def read(self, part, now=NOW):
        with tempfile.TemporaryDirectory() as directory, mock.patch("builtins.print"):
            path = os.path.join(directory, "plan-bus-in.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"lab_pulls": {}, **({"shell_places": part} if part is not None else {})}, handle)
            return plan_step.shell_places_input(path, now)

    def test_the_numbers_and_their_age(self):
        part = {"taken_at": "2026-12-22T19:58:00Z", "sets": {"acme-shell": {"max": 3, "used": 1}, "acme-shell-arm": {"max": 0, "used": 0}}}
        self.assertEqual(self.read(part), {"acme-shell": (3, 1), "acme-shell-arm": (0, 0)})
        self.assertEqual(self.read(part, NOW + timedelta(minutes=3)), {"acme-shell": (3, 1), "acme-shell-arm": (0, 0)})
        self.assertIsNone(self.read(part, NOW + timedelta(minutes=4)), "older than five minutes")
        self.assertIsNone(self.read(part, NOW - timedelta(minutes=10)), "from the future: a clock that cannot be trusted")

    def test_when_the_lab_counted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "in.json")
            for text, at in (('{"shell_places": {"taken_at": "2026-12-22T19:58:00Z"}}', NOW - timedelta(minutes=2)), ('{"shell_places": {"taken_at": "soon"}}', None),
                             ('{"shell_places": []}', None), ("{}", None), ("[]", None), ("x", None)):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                self.assertEqual(plan_step.shell_places_at(path), at, text)
        self.assertIsNone(plan_step.shell_places_at("/nonexistent/in.json"))

    def test_anything_else_is_nothing(self):
        good = {"max": 3, "used": 1}
        for part in (None, [], {"sets": {"a": good}}, {"taken_at": "soon", "sets": {"a": good}}, {"taken_at": "2026-12-22T19:58:00Z", "sets": []},
                     *({"taken_at": "2026-12-22T19:58:00Z", "sets": {"a": {**good, "used": bad}}} for bad in (-1, 1.5, "1", None, True))):
            with self.subTest(part=part):
                self.assertIsNone(self.read(part))
        with mock.patch("builtins.print"):
            self.assertIsNone(plan_step.shell_places_input("/nonexistent/plan-bus-in.json", NOW))


if __name__ == "__main__":
    unittest.main()
