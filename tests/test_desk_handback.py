"""Take over and hand back on the desk (docs/desk.md, "Take over and hand
back"): while a person has the wheel VECTOR takes no screenshot and does
nothing on the desk, the desk stops presenting in Meet, and the brain's next
turn after the hand-back says what happened; the status port's routes."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # scratch.py, from any folder
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import deskd  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)


class Meet:
    """The call's process as Hold uses it: whether it presents, and the commands sent."""

    def __init__(self, sharing):
        self.sharing, self.sent = sharing, []

    def command(self, **command):
        self.sent.append(command)
        return {"ok": True}


def board():
    return deskd.Board(mkdtemp(), deskd.Call(mkdtemp()))


class HoldTest(unittest.TestCase):
    def test_taking_over_pauses_and_stops_presenting_and_the_hand_back_resumes(self):
        b, meet, rechecked = board(), Meet(sharing=True), []
        hold = deskd.Hold(b, meet, recheck=lambda: rechecked.append(1) or "signed_in")
        self.assertEqual(hold.take("Nick"), (200, {"ok": True, "held": True}))
        self.assertTrue(hold.held())
        self.assertEqual(meet.sent, [{"present": False}], "the call stops seeing the desk while a person types on it")
        status = b.status()["wheel"]
        self.assertEqual((status["held"], status["by"]), (True, "Nick"))
        self.assertIn("VECTOR is paused", b.says[-1]["text"])
        self.assertIsNone(hold.turn(), "no turn while it is held")
        self.assertEqual(hold.done("done"), (200, {"ok": True, "held": False, "seat": "signed_in"}))
        self.assertEqual((rechecked, meet.sent[-1], meet.sharing), ([1], {"present": True}, True), "re-checked, and presenting again")
        self.assertEqual(b.status()["wheel"], {"held": False})
        turn = hold.turn()
        self.assertIn("Nick had the desk's wheel and handed it back: done", turn)
        self.assertIn("check where things stand", turn)
        self.assertIsNone(hold.turn(), "told once")

    def test_not_presenting_stays_so_and_a_failed_hand_back_says_so(self):
        b, meet = board(), Meet(sharing=False)
        hold = deskd.Hold(b, meet)
        hold.take("")
        self.assertEqual(b.status()["wheel"]["by"], "an owner")
        hold.done("failed")
        self.assertEqual(meet.sent, [], "nothing presented before, nothing presented after")
        self.assertIn("could not do it", hold.turn())
        self.assertEqual(hold.done("done"), (200, {"ok": True, "held": False, "already": True}))
        self.assertEqual(hold.done("whatever")[0], 400)

    def test_a_wheel_kept_too_long_is_handed_back_by_itself(self):
        now = [1000.0]
        hold = deskd.Hold(board(), clock=lambda: now[0])
        hold.take("Nick")
        now[0] += deskd.HOLD_MOST_SECONDS + 1
        self.assertFalse(hold.held())
        self.assertIn("without handing it back", hold.turn())

    def test_while_held_the_desk_refuses_everything_but_say(self):
        b = board()
        home = mkdtemp()
        desk = deskd.Desk(home, b.call, b, deskd.Artifacts(mkdtemp(), None, b), None, deskd.Desktop(home, 1280, 720))
        self.addCleanup(deskd.close_all)
        desk.hold = deskd.Hold(b)
        desk.hold.take("Nick")
        for action in ("screenshot", "show", "terminal", "page", "present", "join_call"):
            answer = desk.handle(action, {"name": "x", "url": "https://example.org"})
            self.assertFalse(answer["ok"], action)
            self.assertIn("a person has the desk's wheel", answer["error"])
        self.assertTrue(desk.handle("say", {"text": "Waiting for you."})["ok"])
        desk.hold.done("done")
        # Handed back, the desk acts again: the capture itself stands in (no ffmpeg on a test runner).
        with mock.patch.object(deskd, "screenshot", return_value=False) as shot:
            answer = desk.handle("screenshot", {"name": "x"})
        shot.assert_called_once()
        self.assertEqual(answer["error"], "the screen could not be captured")

    def test_the_seat_is_read_again_from_the_tabs(self):
        b = board()
        self.assertEqual(deskd.recheck_seat(b, tabs=lambda: [{"type": "page", "url": "https://myaccount.google.com/"}]), "signed_in")
        self.assertEqual(b.seat, "signed_in")
        b.set_seat("signed_out")
        self.assertEqual(deskd.recheck_seat(b, tabs=lambda: [{"type": "page", "url": "https://example.org/"}]), "unknown")
        self.assertEqual(b.seat, "signed_out", "an unknown read changes nothing")


class StatusPortTest(unittest.TestCase):
    def post(self, port, path, body):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            with error:
                return error.code, {}

    def test_take_and_hand_back_on_the_status_port(self):
        b = board()
        hold = deskd.Hold(b)
        server = deskd.serve_status(b, "127.0.0.1", port=0, hold=hold)
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.assertEqual(self.post(port, "/wheel/take", {"by": "Nick"}), (200, {"ok": True, "held": True}))
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=10) as answer:
            self.assertEqual(json.loads(answer.read())["wheel"]["by"], "Nick")
        self.assertEqual(self.post(port, "/wheel/done", {"outcome": "nope"})[0], 400)
        self.assertEqual(self.post(port, "/wheel/done", {"outcome": "done"})[0], 200)
        self.assertFalse(hold.held())
        bare = deskd.serve_status(b, "127.0.0.1", port=0)
        self.addCleanup(bare.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(bare.shutdown)
        self.assertEqual(self.post(bare.server_address[1], "/wheel/take", {})[0], 404, "a desk with no hold says so")


if __name__ == "__main__":
    unittest.main()
