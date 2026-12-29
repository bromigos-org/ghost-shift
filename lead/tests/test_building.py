"""The lead's building pass (lead/building.py; docs/lead.md, "Starting builders";
docs/sessions.md, "VECTOR's builders"): a builder asked of the store for each
card on the builder lane with none, at most two a pass and while fewer than
three are open, and each open builder's pull request queued once. The
stand-in store holds each ask to the store's own shape (sessions/builders.py,
standard library only)."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import importlib.util  # noqa: E402
import building  # noqa: E402

# The store's own checks, for the stand-in (sessions/builders.py, standard library only), loaded by its
# path: the store's folder on sys.path would shadow the lead's own modules of the same names.
_spec = importlib.util.spec_from_file_location("store_builders", os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions", "builders.py"))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
import lead  # noqa: E402
import test_lead as T  # noqa: E402


def card(ref, title, kind="engine", waits="A builder takes it: work on the engine or the lab"):
    return {"card": ref, "title": title, "kind": kind, "waits_for": waits, "at": None}


class Building(T.Base):
    def setUp(self):
        super().setUp()
        self.due = {"schema": 1, "open": 0,
                    "start": [card("ticket 332", "Port the lab-infra gate into the lab", "lab", "A builder with lab access takes it"),
                              card("GS-41", "Give VECTOR a start_builder tool"), card("ticket 333", "Third card")],
                    "queue": [{"builder_id": "bld_" + "1" * 26, "pr": "bromigos-org/lab-infra#1260", "card": "ticket 330"}]}
        self.asked, self.status = [], 200
        self.store = T.Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)

    def answer_store(self, method, path, body):
        if path == "/v1/builders/due" and method == "GET":
            if self.status != 200:
                return self.status, b'{"error":{"code":"unavailable"}}', "application/json"
            return 200, json.dumps(self.due).encode(), "application/json"
        if path == "/v1/builders" and method == "POST":
            data = json.loads(body)
            asked = B.check_ask(data)
            if asked is None:
                return 400, b'{"error":{"code":"bad_request"}}', "application/json"
            seen = [a for a in self.asked if a["key"] == asked["key"]]
            self.asked.append(asked)
            return 202, json.dumps({"schema": 1, "status": "duplicate" if seen else "queued", "ask_id": "bda_" + "2" * 26, "op": asked["op"],
                                    "by": "lead", "say": "ok"}).encode(), "application/json"
        return 404, b'{"error":{"code":"not_found"}}', "application/json"

    def test_asks_for_two_builders_a_pass_and_queues_the_open_pull_request(self):
        self.assertTrue(self.lead.building.enabled)
        self.assertEqual(self.lead.building.pass_once(), {"started": 2, "queued": 1, "refused": 0})
        starts = [a for a in self.asked if a["op"] == "start"]
        self.assertEqual([(a["card"], a["kind"]) for a in starts], [("ticket 332", "lab"), ("GS-41", "engine")], "two a pass, oldest first")
        self.assertTrue(all(set(a) == {"op", "key", "card", "kind"} for a in starts), "no words: the store writes the brief")
        self.assertTrue(all(a["key"].startswith(f"lead-start/{a['card']}/") for a in starts))
        [queue] = [a for a in self.asked if a["op"] == "queue_pr"]
        self.assertEqual((queue["pr"], queue["key"]), ("bromigos-org/lab-infra#1260", "lead-queue/bromigos-org/lab-infra:1260"))
        # The next pass the same day is the same asks: the store answers duplicate, nothing new starts.
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 0})

    def test_no_start_while_three_builders_are_open(self):
        self.due["open"] = 3
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 1, "refused": 0})
        self.assertEqual([a["op"] for a in self.asked], ["queue_pr"])

    def test_a_store_that_does_not_answer_asks_nothing(self):
        self.status = 503
        self.assertEqual(self.lead.building.pass_once(), {})
        self.assertEqual(self.asked, [])

    def test_a_card_that_is_not_a_card_is_left(self):
        self.due["start"] = [card("not a card", "x"), card("ticket 9", "fine")]
        self.due["queue"] = [{"pr": "https://github.com/o/r/pull/1"}]
        self.assertEqual(self.lead.building.pass_once(), {"started": 1, "queued": 0, "refused": 0})

    def test_off_in_the_settings(self):
        settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url, builders=False,
                                                                     sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.assertFalse(self.make(settings).building.enabled)
        with self.assertRaises(lead.SettingsError):
            lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url, builders="yes",
                                                              sessions_token_file=os.path.join(self.dir.name, "writer"))))


if __name__ == "__main__":
    unittest.main()
