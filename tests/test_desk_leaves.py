"""VECTOR leaves a call by itself once it is over, and says in its log why a
call is held and when that ends (desk/deskd.py InCall; docs/desk.md, "When
VECTOR leaves"). Until 2026-12-26 it stayed until its three-hour cap."""

from __future__ import annotations

import json
import os
import sys
import threading
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "desk"), os.path.join(ROOT, "tests")]

from agentlib import desk as desklib  # noqa: E402
import deskd  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401


class Leaving(unittest.TestCase):
    def setUp(self):
        self.now = [10_000.0]
        self.board = deskd.Board(mkdtemp(), deskd.Call(mkdtemp()))
        self.meet = deskd.InCall(desklib.Settings(enabled=True, people={"sub-nick": "Nick"}), self.board)
        self.meet.clock = lambda: self.now[0]
        self.meet.began = self.now[0]
        self.sent, self.lines = [], []
        self.meet._send = lambda command: self.sent.append(command) or {"ok": True}
        self.meet.conceal = lambda: (True, "")
        for name, made in (("log", self.lines.append), ("show_url", lambda *_a, **_k: {"ok": True})):
            patcher = mock.patch.object(deskd, name, made)
            patcher.start()
            self.addCleanup(patcher.stop)

    def say(self, *events) -> None:
        self.meet.proc = mock.Mock(stdout=[json.dumps(e) + "\n" for e in events], poll=lambda: None)
        self.meet._read()
        self.meet.state = "in_call" if self.meet.joined_at else "out"
        for thread in threading.enumerate():
            if thread.name == "conceal":
                thread.join(5)

    def people(self, *names, readable=True, count=None):
        return {"event": "participants", "names": list(names), "readable": readable,
                "seen": {"people": len(names), "named": len(names), "count": len(names) if count is None else count, "panel": False}}

    def over(self, seconds: float = 0, ends: float = 0.0) -> str:
        self.now[0] += seconds
        return self.meet.over(self.now[0], ends)

    IN = {"event": "state", "state": "in_call", "say": "In."}

    def test_it_leaves_minutes_after_everyone_else(self):
        self.say(self.IN, self.people("You", "Nick"))
        self.assertEqual(self.over(3600), "", "people are there, though nobody speaks")
        self.say(self.people("You"))
        self.assertEqual(self.over(deskd.ALONE_SECONDS - 1), "", "somebody may come back")
        self.say(self.people("You", "Nick"))
        self.assertEqual(self.over(1), "")
        self.say(self.people("You"))
        self.assertEqual(self.over(deskd.ALONE_SECONDS), "everyone else has left the call")

    def test_a_call_nobody_else_comes_to_ends_too(self):
        self.say(self.IN, self.people("You"))
        self.assertEqual(self.over(deskd.NOBODY_CAME_SECONDS - 1), "", "people are late")
        self.assertEqual(self.over(1), "nobody else came to the call")

    def test_alone_by_meets_own_count_though_the_list_reads_nothing(self):
        self.say(self.IN, self.people(readable=False, count=2))
        self.assertEqual(self.over(9000), "", "somebody is there, VECTOR can't tell who")
        self.say(self.people(readable=False, count=1))
        self.assertEqual(self.over(deskd.ALONE_SECONDS), "everyone else has left the call")

    def test_it_leaves_after_the_events_end_once_nobody_speaks(self):
        ends = self.now[0] + 1800
        self.say(self.IN, self.people("You", "Nick"))
        self.now[0] = ends + deskd.EVENT_OVER_SECONDS - 60
        self.say({"event": "caption", "speaker": "Nick", "text": "One more thing."})
        self.assertEqual(self.over(60, ends), "", "the call runs over, and they are talking")
        self.assertEqual(self.over(deskd.EVENT_OVER_SECONDS - 60, ends), "the event is over and nobody has said anything for a while")
        self.assertEqual(self.meet.over(self.now[0], 0.0), "", "with no event's end, silence ends nothing while people are there")

    def test_words_said_in_a_pause_count_and_are_not_kept(self):
        ends = self.now[0]
        self.say(self.IN, self.people(readable=False, count=3))
        self.now[0] += 1000
        self.say({"event": "caption", "speaker": "someone", "text": "The quarterly plan."})
        self.assertEqual(self.over(200, ends), "")
        self.assertEqual(self.meet.heard, [])

    def test_out_of_the_call_the_desk_is_free_soon(self):
        self.say(self.IN, self.people("You", "Nick"), {"event": "done", "why": "ended", "say": "The call has ended."})
        self.assertEqual(self.over(), "the call has ended")
        self.say(self.IN, self.people("You", "Nick"), {"event": "done", "why": "removed", "say": "Removed."})
        self.assertEqual(self.over(deskd.OUT_QUIET_SECONDS - 1), "", "its page may still be in use")
        self.meet.last_word = self.now[0]
        self.assertEqual(self.over(deskd.OUT_QUIET_SECONDS - 1), "")
        self.assertIn("nobody has written to its desk", self.over(1))

    def test_a_join_that_never_got_in_keeps_the_desk_for_the_event(self):
        self.say({"event": "done", "why": "denied", "say": "No."})
        self.assertEqual(self.over(7200), "")
        self.assertTrue(self.over(0, self.now[0] - deskd.EVENT_OVER_SECONDS))

    # ---- the pause, in the log and in the call

    def test_the_log_says_when_a_pause_begins_why_and_when_it_ends_and_never_a_name(self):
        self.say(self.IN, self.people("You", "Nick"))
        self.assertEqual([line for line in self.lines if line.startswith(("paused", "carries", "in the call"))],
                         ["paused: VECTOR cannot read who is in the call",
                          "in the call: 1 besides VECTOR, 0 of them not on the people list (2 of 2 with a name, Meet counts 2)",
                          "carries on: the list of people reads clean"])
        self.say(self.people("You", "Nick", "Pat Visitor"))
        self.assertIn("paused: someone not on the company's list is in the call", self.lines)
        self.assertNotIn("Pat", " ".join(self.lines))

    def test_the_brain_is_told_once_that_it_is_in_and_only_when_nothing_is_held(self):
        self.say(self.IN, self.people("You", "Nick", "Pat Visitor"))
        self.assertEqual(self.meet.take(), [])
        self.say(self.people("You", "Nick"), self.people("You"), self.people("You", "Nick"))
        self.assertEqual([t["text"][:17] for t in self.meet.take()], ["Meet let VECTOR i"])

    def test_someone_outside_who_was_there_first_is_told_as_one_who_joins(self):
        # The list can't be read as VECTOR gets in, so the page is hidden already when it shows who is there.
        self.say(self.IN, self.people("You", "Nick", "Pat Visitor"), self.people("You", "Nick", "Pat Visitor", "Sam Visitor"))
        self.assertEqual(sum("has paused" in str(c.get("chat")) for c in self.sent), 1, "once")
        self.assertEqual(self.board.held, "someone not on the company's list is in the call")
        self.say(self.people("You", "Nick"))
        self.assertEqual(self.board.held, "")

    def test_somebody_else_called_vector_is_somebody_else(self):
        self.say(self.IN, self.people("You", "Nick", "VECTOR notes"))
        self.assertTrue(self.meet.present)
        self.say(self.people("VECTOR", "Nick"))
        self.assertFalse(self.meet.present, "the People panel gives VECTOR's own row its name")

    def test_whatever_a_guest_is_called_they_are_not_vector(self):
        """A guest who calls himself "You" was taken for VECTOR's own tile: the list read clean and nothing paused."""
        nameless = "Somebody with no visible name"
        for own, guest, outside in (
                ("You", "You", "You (another person)"), ("You", " you ", "you (another person)"), ("You", "VECTOR", "VECTOR"),
                ("You", "Vector Ghost", "Vector Ghost"), ("You", "\u200b\u2060", nameless), ("You", "", nameless), ("You", "\u3164", nameless),
                ("You", "You (another person)", "You (another person)"),
                # Its own tile isn't known: everybody goes by name.
                ("VECTOR", "You", "VECTOR"), ("VECTOR", " you ", "VECTOR"), ("VECTOR", "VECTOR", "VECTOR (another person)"),
                ("VECTOR", "Vector Ghost", "Vector Ghost (another person)"), ("VECTOR", "\u200b\u2060", nameless)):
            for order in ([own, "Nick", guest], [guest, "Nick", own]):
                with self.subTest(own=own, guest=guest, first=order[0]):
                    self.setUp()
                    self.say(self.IN, self.people(own, "Nick"))
                    self.assertFalse(self.meet.present)
                    self.say(self.people(*order))
                    self.assertTrue(self.meet.present and self.board.outsider_present())
                    if order[0] == own:
                        self.assertEqual(self.meet.outsiders, [outside])
                    self.assertEqual(self.board.held, "someone not on the company's list is in the call")

    def test_vector_is_not_alone_when_the_count_says_otherwise(self):
        for own in ("You", "VECTOR"):
            self.setUp()
            self.say(self.IN, self.people(own), {**self.people(own), "seen": {"people": 1, "named": 1, "count": 2, "panel": False}})
            self.assertTrue(self.meet.present)
            self.assertEqual(self.over(deskd.NOBODY_CAME_SECONDS * 2), "", "nor does it leave")
            self.say(self.people(own, own))
            self.assertEqual(self.over(deskd.NOBODY_CAME_SECONDS * 2), "", "two by its name are two people")

    def test_the_call_is_told_each_time_somebody_outside_comes(self):
        told = lambda: sum("has paused" in str(c.get("chat")) for c in self.sent)  # noqa: E731
        self.say(self.IN, self.people("You", "Nick"), self.people("You", "Nick", "Pat Visitor"))
        self.assertEqual(told(), 1)
        self.say(self.people("You", "Nick", "Pat Visitor", "Sam Visitor"))
        self.assertEqual(told(), 1, "paused already")
        self.say(self.people("You", "Nick"))
        self.now[0] += 3600
        self.say(self.people("You", "Nick", "Sam Visitor"))
        self.assertEqual(told(), 2, "an hour later, somebody else")

    def test_presenting_that_hides_the_list_does_not_start_again_and_again(self):
        self.say(self.IN, self.people("You", "Nick"))
        for _ in range(3):
            self.meet.share(True)
            self.say(self.people("You", readable=False, count=3))
            self.say(self.people("You", "Nick"))
        self.assertEqual([c["present"] for c in self.sent if "present" in c],
                         [False, True, False, True, True, False, True, False], "back by itself once, then only when asked")


class TheLoop(unittest.TestCase):
    def test_the_desk_ends_the_call_that_is_over(self):
        home, out = mkdtemp(), mkdtemp()
        call = deskd.Call(mkdtemp())
        board = deskd.Board(os.path.join(home, "shown"), call)
        ended = []
        desktop = mock.Mock(model=None, model_dir="", model_problem="", env={}, width=10, height=10)
        with mock.patch.dict(os.environ, {"DESK_CALL_END": "1700000000"}), mock.patch.object(deskd, "serve_api", return_value=mock.Mock()), \
                mock.patch.object(deskd, "live_call", return_value=None), mock.patch.object(deskd.Mailbox, "poll", return_value=[]), \
                mock.patch.object(deskd, "EVENT_OVER_SECONDS", 0), mock.patch.object(deskd.Desk, "report") as report:
            code = deskd.take_call(types.SimpleNamespace(brain="none"), home, out, desklib.Settings(enabled=True, people={}), call, board, desktop,
                                   None, None, threading.Event(), deskd.time.time() + 20, [], ending=lambda: ended.append(board.state))
        self.assertEqual((code, len(ended)), (0, 1))
        self.assertIn("call-over", [c.args[0] for c in report.call_args_list])
        with open(os.path.join(out, "desk.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["schema"], 1)


if __name__ == "__main__":
    unittest.main()
