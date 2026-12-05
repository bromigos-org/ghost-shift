"""A merged change's step on its Plane item (docs/plane.md, "Shipping";
EXAMPLE-1233): an update's `shipping` replaces the item's one
`shipping:<step>` label, or takes it off at `none`; the item's other labels
stay; nothing else is taken. On test_triage_move's stand-in Plane."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
from test_triage_move import KEY, Moving  # noqa: E402


def body(shipping, key="shipping/app/13/pin", **extra):
    return json.dumps({"updates": [{"project": "ACME", "item": f"key:{KEY}", "key": key, "text": "Shipping, waiting for the lab pin.", "links": [],
                                    "state": "", "shipping": shipping, **extra}]}).encode()


class Parse(unittest.TestCase):
    def test_only_a_step_or_none(self):
        for step in ("pin", "roll", "publish", "check", "none", ""):
            (parsed,) = broker.parse_plane_updates(body(step))
            self.assertEqual(parsed["shipping"], step)
        for bad in ("live", "shipping:pin", "PIN", 3, None):
            self.assertIsNone(broker.parse_plane_updates(body(bad)), bad)

    def test_left_out_is_no_change(self):
        update = json.loads(body("pin"))
        del update["updates"][0]["shipping"]
        (parsed,) = broker.parse_plane_updates(json.dumps(update).encode())
        self.assertEqual(parsed["shipping"], "")


class Label(unittest.TestCase):
    setUp = Moving.setUp                                          # the same stand-in Plane and desk, without Moving's tests

    def send(self, step, key):
        (parsed,) = broker.parse_plane_updates(body(step, key=key))
        return self.desk.updates("example", [parsed])[0]

    def names(self, work):
        return sorted(self.plane.labels.get(label, label) for label in self.plane.intake[0]["issue_detail"]["labels"]) if work is None else \
            sorted(self.plane.labels.get(label, label) for label in self.plane.all_items()[0]["labels"])

    def test_one_step_at_a_time_and_off_when_live(self):
        self.plane.admin = True
        work = self.plane.file_intake()
        self.plane.intake[0]["status"] = 1                       # an ordinary item now
        self.plane.intake[0]["issue_detail"]["labels"] = ["eeeeeeee-eeee-4eee-8eee-000000000001"]   # a person's label stays
        result = self.send("pin", "shipping/app/13/pin")
        self.assertEqual((result["result"], result["shipping"]), ("posted", "ok"))
        self.assertEqual(self.names(work), ["eeeeeeee-eeee-4eee-8eee-000000000001", "shipping:pin"])
        self.send("roll", "shipping/app/13/roll")
        self.assertEqual(self.names(work), ["eeeeeeee-eeee-4eee-8eee-000000000001", "shipping:roll"])
        result = self.send("none", "live/app/13")
        self.assertEqual(result["shipping"], "ok")
        self.assertEqual(self.names(work), ["eeeeeeee-eeee-4eee-8eee-000000000001"])

    def test_only_with_a_new_comment(self):
        self.plane.admin = True
        work = self.plane.file_intake()
        self.plane.intake[0]["status"] = 1
        self.send("pin", "shipping/app/13/pin")
        self.plane.intake[0]["issue_detail"]["labels"] = []      # a person took it off
        again = self.send("pin", "shipping/app/13/pin")
        self.assertEqual(again["result"], "present")
        self.assertEqual(self.names(work), [], "a key Plane has already changes nothing")


if __name__ == "__main__":
    unittest.main()
