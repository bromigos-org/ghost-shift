"""ticket 308 as VECTOR narrowed it (control#7036, 2026-12-27): on a simulated
call, an ask said aloud is extracted by the first rolling pass after it is
said, is on the shared screen within the pass interval, becomes a filed
ticket within the configured interval, and the wrap-up after the call
reconciles it instead of discovering it again (desk/livecall.py;
agentlib/wrapup.py `reconcile`; docs/desk.md, "Heard in the call").

The call runs on a clock of its own through the desk's real transcript,
passes, board, ticket tool and live.json. The stand-ins are those of
tests/test_live_call.py: the lab's model answers as the gateway does and
refuses a prompt past its context with an HTTP 400, as LiteLLM does; the
broker answers `/v1/session/call-item`, `/v1/session/ticket` and
`/v1/session/tickets` as broker/callitems.py and broker/desktickets.py do.
The screen is read where the live view reads it, the board's state.json.
Fixtures only: a real call's delay is measured by
docs/desk-live-call-checklist.md, never here."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import test_live_call as tl
from test_live_call import deskd, livecall, tg  # noqa: F401  (the desk's path, as test_live_call sets it)
from scratch import tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

from agentlib import desk as desklib, wrapup

ASK = "Nick will move the weekly report to Monday mornings."
# (seconds into the call, who, what). Sam and Nick are the company's people.
CARRIES_ON = [
    (0, "Nick", "Okay, quick one before we go."),
    (5, "Sam", ASK),
    (20, "Nick", "Decided: the trial stays at 14 days."),
    (40, "Sam", "Thanks, that is all from me."),
]
LAST_WORDS = [
    (0, "Nick", "Okay, quick one before we go."),
    (5, "Sam", ASK),
]


class SimulatedCall(tl.Case):
    """One call played second by second. Each second: the live clock's tick
    (a pass when one is due, an ask offered when it has stood long enough),
    then the desk's brain answers any turn at once with the `ticket` tool,
    then the screen is read."""

    def run_call(self, call, tail=120):
        self.began = self.clock.at
        self.said_at, self.on_screen_at, self.filed_at = {}, {}, {}
        self.passes_when_said, self.attempts_when_said, self.shown_on_attempt = {}, {}, {}
        pending = list(call)
        with mock.patch.object(deskd, "broker_call", side_effect=self.broker):
            end = call[-1][0] + tail
            for second in range(end + 1):
                self.clock.at = self.began + second
                while pending and pending[0][0] == second:
                    _, who, text = pending.pop(0)
                    self.live.hear(who, text, "caption")
                    self.said_at[text] = self.clock.at
                    self.passes_when_said[text] = self.extractor.passes["count"]
                    self.attempts_when_said[text] = self.attempts()
                self.tick()
                for turn in self.live.take_turns():
                    identity = next(i["identity"] for i in self.extractor.items.values() if i["identity"] in turn)
                    title = self.live.item(identity)["title"]
                    answer = self.desk.handle("ticket", {"ticket": tg.proposal(title), "item": identity})
                    self.assertTrue(answer.get("now"), answer)
                for title, card in self.cards().items():
                    self.on_screen_at.setdefault(title, self.clock.at)
                    self.shown_on_attempt.setdefault(title, self.attempts())
                    if card["label"].startswith("Filed"):
                        self.filed_at.setdefault(title, self.clock.at)
            self.flush()

    def attempts(self):
        """Every pass started so far, the ones that came back and the ones that failed."""
        return self.extractor.passes["count"] + self.extractor.passes["failed"]

    def assert_first_pass_after(self, said, title):
        """The item was first on the screen from the very first pass started
        after its words were said: not a later one that made up for a missed pass."""
        self.assertEqual(self.shown_on_attempt[title], self.attempts_when_said[said] + 1,
                         f"{title!r} first shown on pass {self.shown_on_attempt[title]}, said before pass {self.attempts_when_said[said] + 1}")

    def ask_item(self):
        [item] = [i for i in self.extractor.items.values() if i["quote"] == ASK]
        return item


class TheAsk(SimulatedCall):
    def test_extracted_within_one_pass_and_on_the_screen_within_the_interval(self):
        self.run_call(CARRIES_ON)
        item = self.ask_item()
        self.assertEqual((item["type"], item["owner"], item["speaker"]), ("action", "Nick", "Sam"))
        # Extracted by the first pass after it was said: one pass, never two.
        passes_before = self.passes_when_said[ASK]
        self.assertEqual(self.extractor.passes["failed"], 0)
        self.assert_first_pass_after(ASK, item["title"])
        shown_after = self.on_screen_at[item["title"]] - self.said_at[ASK]
        self.assertLessEqual(shown_after, livecall.EVERY_SECONDS, "on the shared screen within one pass interval")
        self.assertEqual(item["heard_at"] - self.said_at[ASK], shown_after, "shown in the same tick the pass heard it")
        passes_by_then = [b for b in self.model.bodies[passes_before:] if f"L{item['line']:04d} |" in b["messages"][1]["content"]]
        self.assertTrue(passes_by_then)
        self.assertIn(f"the new lines start at L{item['line']:04d}", passes_by_then[0]["messages"][1]["content"],
                      "the first pass that read its line as new extracted it")
        # The decision said later is on the screen too, from its own first pass.
        decision = next(i for i in self.extractor.items.values() if i["type"] == "decision")
        self.assertLessEqual(self.on_screen_at[decision["title"]] - self.said_at["Decided: the trial stays at 14 days."], livecall.EVERY_SECONDS)
        self.assert_first_pass_after("Decided: the trial stays at 14 days.", decision["title"])
        # The board shows the founders' words as text, with the line and speaker.
        card = self.cards()[item["title"]]
        self.assertEqual((card["speaker"], card["line"], card["quote"]), ("Sam", f"L{item['line']:04d}", ASK))

    def test_a_missed_pass_is_caught_even_within_one_pass_interval(self):
        # The first pass after the ask fails at the gateway (as an unreachable
        # gateway does: localmodel._post (agentlib/localmodel.py:426) lets
        # urllib.request.urlopen raise URLError). The next pass, a
        # second later, extracts it well inside EVERY_SECONDS: the time alone
        # would pass, the pass count does not.
        real, calls = self.model, []

        def flaky(url, key, body, timeout):
            calls.append(body)
            if len(calls) == 2:
                raise livecall.urllib.error.URLError("connection refused")
            return real(url, key, body, timeout)

        self.extractor.post = flaky
        self.run_call(CARRIES_ON)
        item = self.ask_item()
        self.assertEqual(self.extractor.passes["failed"], 1)
        self.assertLessEqual(self.on_screen_at[item["title"]] - self.said_at[ASK], livecall.EVERY_SECONDS)
        self.assertEqual(self.shown_on_attempt[item["title"]], self.attempts_when_said[ASK] + 2)
        with self.assertRaises(AssertionError):
            self.assert_first_pass_after(ASK, item["title"])

    def test_filed_within_the_interval_when_the_call_carries_on(self):
        self.run_call(CARRIES_ON)
        item = self.ask_item()
        self.assertEqual(len(self.broker.tickets), 1, "handed over once, through the broker's ticket route")
        self.assertEqual(self.broker.tickets[0]["key"], "1")
        self.assertEqual((item["state"], item["ticket"]), ("recorded", 1))
        filed_after = self.filed_at[item["title"]] - self.said_at[ASK]
        self.assertLessEqual(filed_after, livecall.EVERY_SECONDS, "a filed ticket within one pass interval of being said")
        self.assertEqual(item["filed_at"], self.filed_at[item["title"]], "the measured time is the time the screen said Filed")
        record = next(i for i in self.live.summary()["items"] if i["identity"] == item["identity"])
        self.assertEqual(record["seconds"]["said_to_screen"] + record["seconds"]["screen_to_filed"], filed_after, "written down in live.json")
        # The store has the item's change to recorded under the same identity, metadata only.
        stored = [b["item"] for b in self.broker.items if b["item"]["identity"] == item["identity"]]
        self.assertEqual([s["state"] for s in stored][-1], "recorded")
        self.assertFalse({"quote", "speaker", "line"} & {k for s in stored for k in s}, "never the call's words")
        # Then the tick starts it, and the card follows the ticket.
        with mock.patch.object(deskd, "broker_call", side_effect=self.broker):
            self.desk.read_tickets(force=True)
        self.assertEqual(self.cards()[item["title"]]["label"], "Started · app#77")

    def test_filed_within_the_hold_when_the_ask_is_the_last_thing_said(self):
        # No later pass to confirm it still stands: it is held HOLD_SECONDS
        # (a founder may take it back in the next breath), then offered.
        self.run_call(LAST_WORDS)
        item = self.ask_item()
        self.assert_first_pass_after(ASK, item["title"])
        filed_after = self.filed_at[item["title"]] - self.said_at[ASK]
        self.assertLessEqual(filed_after, livecall.PAUSE_SECONDS + livecall.HOLD_SECONDS)
        self.assertGreaterEqual(filed_after, livecall.HOLD_SECONDS, "held, not filed in the same breath")
        self.assertEqual(len(self.broker.tickets), 1)


class TheWrapup(SimulatedCall):
    """After the call: the desk's live.json, read back as the wrap-up reads
    it, against the call's record as Meet wrote it."""

    RECORD = "\n".join(f"{who}: {text}" for _, who, text in CARRIES_ON)

    def heard(self):
        self.run_call(CARRIES_ON)
        path = os.path.join(self.home, desklib.LIVE_FILE)
        self.live.write(path)
        with open(path, encoding="utf-8") as handle:
            return desklib.live_items(json.load(handle))

    def test_reconcile_keeps_the_live_ticket_when_the_reading_found_it_too(self):
        heard = self.heard()
        found = {"items": [{"type": "action", "title": "Move the weekly report", "quote": ASK, "line": 2, "speaker": "Sam", "owner": "Nick"}]}
        built = wrapup.build(f"```json\n{json.dumps(found)}\n```", self.RECORD, set())
        self.assertEqual([i["line"] for i in built["uncaptured"]], [2], "without the desk, the wrap-up would file it")
        wrapup.reconcile(built, heard, self.RECORD)
        [item] = [i for i in built["items"] if i["line"] == 2]
        self.assertEqual(item["live"]["state"], "recorded")
        self.assertTrue(item["live_filed"])
        self.assertNotIn(2, [i["line"] for i in built["uncaptured"]], "reconciled: never filed twice")
        self.assertEqual(built["heard_unverified"], [])

    def test_reconcile_places_what_the_reading_missed_at_the_records_line(self):
        heard = self.heard()
        built = wrapup.build("```json\n{\"items\": []}\n```", self.RECORD, set())
        wrapup.reconcile(built, heard, self.RECORD)
        [item] = [i for i in built["items"] if i["type"] == "action"]
        self.assertEqual((item["line"], item["quote"], item["live"]["state"]), (2, ASK, "recorded"))
        self.assertTrue(item["live_filed"])
        self.assertEqual(built["uncaptured"], [], "the desk filed it in the call; the wrap-up does not file it again")
        self.assertIn(3, [i["line"] for i in built["items"] if i["type"] == "decision"], "the decision heard live is on the record too")


if __name__ == "__main__":
    unittest.main()
