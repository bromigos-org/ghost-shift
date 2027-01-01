"""New tracker items (scripts/tickets_tick.py `create`): what a person or the
lead asked for before what the system files by itself, since the broker makes
40 a day. 2026-12-17: of 431 items asked, 192 were unstick follow-ups and 129
findings, and a proposal waited about four hours behind them."""

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

import tickets_tick
from agentlib import trackers


def item(key):
    return {"kind": "plane", "item": {"key": key, "title": "A title", "text": "words", "project": "BROMI"}}


class Order(unittest.TestCase):
    def step(self, source, create, resend, slow=0.0):
        """The keys sent, what the step said, and the results kept, when each answer takes `slow` seconds."""
        sent, now = [], [0.0]

        def call(broker, path, body, most):
            batch = json.loads(body)["items"]
            now[0] += slow
            sent.extend(i["key"] for i in batch)
            return 200, {"results": [{"key": i["key"], "result": "created"} for i in batch]}

        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "tracker-create.json"), "w") as handle:
                json.dump({"items": [dict(item(key), kind=source.kind) for key in create]}, handle)
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump({"tracker_resend": [dict(item(key), kind=source.kind) for key in resend]}, handle)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()), mock.patch.object(tickets_tick.time, "monotonic", lambda: now[0]):
                said = tickets_tick.create(source, plan, directory)
            with open(os.path.join(directory, "tracker-results.json")) as handle:
                kept = [r["key"] for r in json.load(handle)["results"]]
        return sent, said, kept

    def test_a_proposal_goes_before_the_systems_own(self):
        own = [f"unstick/app/{n}/follow" for n in range(12)] + [f"finding/{n:016x}/20261217" for n in range(5)]
        asked = ["lead/9b2ef76fefe51629f1708a8a77b2717d", "ghost/1/schedule/3"]
        again = ["builder/agents/3628", "parts/x/1"]
        sent, _said, _kept = self.step(trackers.LINEAR, own + asked, again)
        self.assertEqual(sent, asked + ["builder/agents/3628"] + own + ["parts/x/1"], "Linear has a cap: a person's first, sent again or not; the parts last")
        sent, _said, _kept = self.step(trackers.PLANE, own + asked, again)
        self.assertEqual(sent, asked + own + again, "Plane has none: this tick's own first")

    def test_a_slow_plane_holds_back_only_what_was_sent_before(self):
        new, again = [f"security/{n:016x}" for n in range(10)] + ["parts/new/1"], [f"schedule/brief/1/{n}" for n in range(800)]
        sent, said, kept = self.step(trackers.PLANE, new, again, slow=30.0)
        self.assertEqual(sent[:11], new)
        self.assertEqual(kept, sent, "what became of the ones sent is kept")
        self.assertIn(f"{811 - len(sent)} left for the next tick", said)
        self.assertLess(len(sent) / 10 * 30, 290, "well before the step is stopped")
        sent, said, _kept = self.step(trackers.PLANE, new, again)
        self.assertEqual(len(sent), 811)
        self.assertNotIn("left for the next tick", said)


if __name__ == "__main__":
    unittest.main()
