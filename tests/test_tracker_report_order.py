"""The tick's step that tells the trackers (scripts/tickets_tick.py `report`):
a founder's choice first, what the tracker already has last, and the step
stops in time for what comes after it. 2026-12-17: 2,205 updates a tick, 819
of them already there, took the step to its five-minute limit three times,
the 42 choices were at places 1,975 to 2,017 and never sent, and the step
never got to tell the session store what came of them."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

import tickets_tick
from agentlib import choices, trackers

ITEM = "11111111-2222-3333-4444-555555555555"


def update(key, **more):
    return {"project": "BROMI", "item": "ref:ticket 12" if key.startswith("choice/") else ITEM, "key": key, "text": "words", "links": [], "state": "", **more}


class Order(unittest.TestCase):
    def report(self, updates, clock=None, bad=(), status=400):
        """`bad`: the keys the broker does not take, each with its whole batch, as broker.py `parse_plane_updates` does."""
        sent, self.printed = [], io.StringIO()

        def call(broker, path, body, most):
            if path == "/v1/plane/known":
                return 404, {}                      # an older broker: everything goes, in turn
            batch = json.loads(body)["updates"]
            sent.append([u["key"] for u in batch])
            if any(u["key"].startswith(tuple(bad)) for u in batch):
                return status, {"error": "bad request"}
            return 200, {"results": [{"item": u["item"], "key": u["key"], "result": "present"} for u in batch]}

        cfg = fx.cfg()
        with tempfile.TemporaryDirectory() as directory:
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump({"plane_updates": updates}, handle)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: cfg), mock.patch.object(tickets_tick, "_clock", clock or (lambda: 0.0)), \
                    mock.patch.object(tickets_tick, "_keep_choice_results", lambda *a: None), \
                    contextlib.redirect_stdout(self.printed):
                said = tickets_tick.report(trackers.PLANE, plan, os.path.join(directory, "results.json"))
        return sent, said

    def test_choices_go_first_and_what_is_sent_every_tick_goes_last(self):
        bulk = [update(f"closed/app/{n}") for n in range(60)] + [update(f"run/app/{n}") for n in range(40)]
        fresh = [update("needs/app/7"), update("choice/abc/accept")]
        sent, _said = self.report(bulk + fresh)
        flat = [k for batch in sent for k in batch]
        self.assertEqual(flat[:2], ["choice/abc/accept", "needs/app/7"])
        self.assertEqual(len(flat), 102)
        self.assertTrue(all(len(b) <= tickets_tick.MAX_UPDATES for b in sent))

    def test_the_step_stops_in_time_and_says_how_many_wait(self):
        ticks = iter(range(0, 10_000, 40))
        sent, said = self.report([update(f"closed/app/{n}") for n in range(200)] + [update("choice/abc/accept")], clock=lambda: float(next(ticks)))
        self.assertEqual(sent[0][0], "choice/abc/accept")
        self.assertLess(len(sent), 10, "it stops before the step's limit")
        self.assertIn("present", said.replace("it had already", "present"))
        self.assertLessEqual(tickets_tick.REPORT_SECONDS * 2, 5 * 60, "half the step: the notes and the choices' outcomes come after it")

    def test_an_update_the_broker_refuses_holds_up_itself_alone(self):
        """2026-12-23: five closes whose link had no server ended the step in every tick for three hours, and what the
        lead had decided reached no ticket."""
        plain = [update(f"handoffover/app/{n}") for n in range(3)] + [update(f"needs/app/{n}") for n in range(40)]
        lead = [update(f"triage/decline/{n}", lane="none", state="group:cancelled") for n in range(25)]
        sent, said = self.report(plain + lead, bad=("handoffover/", "triage/decline/7"))
        taken = {batch_key for batch in sent for batch_key in batch} - {f"handoffover/app/{n}" for n in range(3)} - {"triage/decline/7"}
        self.assertEqual(taken, {u["key"] for u in plain[3:] + lead} - {"triage/decline/7"})
        self.assertIn("64 it had already, 0 failed, 4 refused, 0 not sent.", said)
        warned = [line for line in self.printed.getvalue().splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warned), 1, warned)
        self.assertIn("4 update(s) refused by the account broker, 0 not sent this tick", warned[0])
        self.assertIn(f"The first refused: handoffover/app/0 for item {ITEM} (bad request)", warned[0])

    def test_a_form_the_broker_does_not_know_is_not_asked_one_by_one_for_ever(self):
        lead = [update(f"triage/accept/{n}", lane="none") for n in range(100)]
        sent, said = self.report([update("needs/app/1")] + lead, bad=("triage/",))
        self.assertEqual(len(sent), 1 + 1 + tickets_tick.MAX_UPDATES)
        self.assertIn("the account broker does not take the lead's decisions yet (an older broker); 100 wait for it", self.printed.getvalue())
        self.assertIn("100 refused", said)

    def test_a_broker_that_fails_says_how_much_was_left(self):
        with self.assertRaisesRegex(tickets_tick.NotDone, r"0 posted, 0 refused, 30 not sent"):
            self.report([update(f"needs/app/{n}") for n in range(30)], bad=("needs/",), status=503)

    def test_what_time_left_out_is_a_warning_with_its_number(self):
        ticks = iter(range(0, 10_000, 40))
        _sent, said = self.report([update(f"closed/app/{n}") for n in range(200)], clock=lambda: float(next(ticks)))
        self.assertRegex(self.printed.getvalue(), r"::warning::Plane: 0 update\(s\) refused by the account broker, [1-9][0-9]* not sent this tick\n")
        self.assertRegex(said, r"[1-9][0-9]* not sent\.")


class Choices(unittest.TestCase):
    def test_a_founders_choice_is_read_before_the_closes(self):
        doc = {"choices": [{"choice_id": "cho_" + f"{n:026d}", "choice": "close_done", "brief": "x", "issue": None, "item": "abc",
                            "detail": {"tracker": "plane", "ref": "ticket 1", "project": "BROMI"}} for n in range(60)]
               + [{"choice_id": "cho_" + "z" * 26, "choice": "accept", "brief": "y", "issue": None, "item": "def"}]}
        found = choices.parse(doc)
        self.assertEqual(len(found), 50)
        self.assertEqual(found[0]["choice"], "accept")


if __name__ == "__main__":
    unittest.main()
