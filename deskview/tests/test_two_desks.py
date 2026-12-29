"""One view, two desks (docs/desk-always-on.md, "Tried out on named calls"):
the workflow's and the always-on one, and the view shows the one in use."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import deskview  # noqa: E402

OLD, NEW = deskview.Desk("desk-view.example", "x11vnc"), deskview.Desk("desk.example", "kasm")
DOWN, CALL = (0, {}), (200, {"state": "listening"})
REST, BUSY = (200, {"service": True, "in_call": False}), (200, {"service": True, "in_call": True})


class TwoDesks(unittest.TestCase):
    def setUp(self):
        self.said, self.time, self.moved = {OLD: DOWN, NEW: REST}, 0.0, mock.Mock()
        self.asked = 0
        self.desks = deskview.Desks([OLD, NEW], 5901, ask=self.ask, clock=lambda: self.time, moved=self.moved)
        patched = mock.patch.object(deskview, "log")
        patched.start()
        self.addCleanup(patched.stop)

    def ask(self, desk):
        self.asked += 1
        return self.said[desk]

    def later(self, old=None, new=None, times=1):
        self.said = {OLD: old or self.said[OLD], NEW: new or self.said[NEW]}
        for _ in range(times):
            self.time += deskview.DESKS_SECONDS
            shown = self.desks.now()
        return shown

    def test_at_rest_it_is_the_one_that_is_up(self):
        self.assertEqual(self.desks.now(), NEW)
        self.assertEqual(self.later(times=3), NEW)
        self.assertEqual(self.moved.call_count, 1)

    def test_a_call_on_the_workflows_desk_is_shown_and_its_end_goes_back(self):
        self.desks.now()
        self.assertEqual(self.later(old=CALL), OLD)
        self.assertEqual(self.later(old=DOWN, times=2), OLD, "an answer or two missed is no end")
        self.assertEqual(self.later(old=CALL), OLD)
        self.assertEqual(self.later(old=DOWN, times=3), NEW)

    def test_a_desk_in_use_is_never_left_for_the_other(self):
        self.assertEqual(self.later(new=BUSY), NEW)
        self.assertEqual(self.later(old=CALL, times=5), NEW, "a sign-in under somebody's hands")
        self.assertEqual(self.later(new=(200, {"service": True, "in_call": False, "wheel": {"held": True}}), times=5), NEW, "and a wheel")
        self.assertEqual(self.later(new=REST), OLD)
        self.assertEqual(self.later(new=BUSY, times=5), OLD)

    def test_it_asks_once_in_five_seconds_and_a_company_with_one_desk_never(self):
        for _ in range(9):
            self.desks.now()
        self.assertEqual(self.asked, 2)
        one = deskview.Desks([OLD], 5901, ask=mock.Mock(side_effect=AssertionError))
        self.assertEqual(one.now(), OLD)

    def test_while_a_person_acts_on_a_desk_the_view_stays_with_it(self):
        """What they type goes where they look: through a control screen's whole life, a request on the desk, and the wheel."""
        self.desks.now()
        pin = self.desks.pin()
        self.assertEqual(pin.desk, NEW)
        self.assertEqual(self.later(old=CALL, new=DOWN, times=9), NEW, "even when it no longer answers")
        with self.desks.pin():
            pin.release()
            pin.release()
            self.assertEqual(self.later(), NEW, "another one still does")
        self.assertEqual(self.later(), NEW, "an answer missed is no end")
        self.assertEqual(self.later(times=2), OLD)
        self.desks.held = lambda: True
        self.assertEqual(self.later(old=DOWN, new=BUSY, times=9), OLD)

    def test_a_person_who_starts_to_act_while_the_desks_are_asked_keeps_theirs(self):
        self.desks.now()
        pins = []

        def ask(desk):
            if not pins:
                pins.append(self.desks.pin())       # the reader is at it: this one doesn't wait, and has the desk shown now
            return {OLD: CALL, NEW: REST}[desk]
        self.desks.ask = ask
        self.time += deskview.DESKS_SECONDS
        self.assertEqual((self.desks.now(), pins[0].desk), (NEW, NEW))

    def test_nobody_waits_for_a_desk_that_does_not_answer(self):
        self.desks.now()
        asked, answer = threading.Event(), threading.Event()

        def ask(desk):
            asked.set()
            answer.wait(10)
            return self.said[desk]
        self.desks.ask = ask
        self.time += deskview.DESKS_SECONDS
        reader = threading.Thread(target=self.desks.now)
        reader.start()
        self.assertTrue(asked.wait(5))
        self.assertEqual(self.desks.now(), NEW)
        self.assertTrue(reader.is_alive())
        answer.set()
        reader.join(5)

    def test_nothing_up_is_the_first(self):
        self.assertEqual(self.later(new=DOWN, times=4), OLD)


class Settings(unittest.TestCase):
    def config(self, **desk):
        return deskview.Config({"tenant": "example", "store": "http://store", "origin": "https://desk.example.org", "state_dir": tempfile.gettempdir(),
                                "desk": {"host": OLD.host, **desk}})

    def test_the_second_desk_has_its_own_screen(self):
        self.assertEqual(self.config().desks, [OLD])
        self.assertEqual(self.config(always_on={"host": NEW.host}).desks, [OLD, NEW])
        for bad in ({}, {"host": OLD.host}, {"host": "Desk!"}, {"host": NEW.host, "screen": "vnc"}, {"host": NEW.host, "port": 1}, "desk.example"):
            with self.assertRaises(SystemExit, msg=bad):
                self.config(always_on=bad)

    def test_a_desk_nobody_starts_is_never_said_to_wait_for_a_start(self):
        """With both desks configured, and with the always-on one alone once it has said what it is."""
        def said(view, answer):
            with mock.patch.object(view, "desk", return_value=answer), mock.patch.object(view, "call_as", return_value=(404, {})):
                return view.call_session({"sub": "s"})[1]
        both, one = (deskview.View(self.config(**more), mock.Mock()) for more in ({"always_on": {"host": NEW.host}}, {}))
        self.assertEqual(said(both, (0, {})), {"state": "away", "always_on": True, "say": "VECTOR's desk does not answer"})
        self.assertIn("Start it from the Desk workflow", said(one, (0, {}))["say"])
        self.assertEqual(said(one, (200, {"state": "ready", "service": True, "issue": 0, "repo": ""}))["state"], "ready")
        self.assertIs(said(one, (0, {})).get("always_on"), True)

    def test_a_check_window_is_the_desks_that_opened_it(self):
        with tempfile.TemporaryDirectory() as folder:
            view = deskview.View(self.config(always_on={"host": NEW.host}), deskview.SignIns(folder))
            view.check_until["key"] = (time.time() + 60, NEW)
            view.desks.shown = NEW
            self.assertGreater(view.check_window({"key": "key"}), 0)
            view.check_until["key"] = (time.time() + 60, NEW)
            view.desks.shown = OLD
            self.assertEqual(view.check_window({"key": "key"}), 0, "never the other desk's call")

    def test_with_two_desks_a_password_is_typed_only_beside_an_open_control_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            view = deskview.View(self.config(always_on={"host": NEW.host}), deskview.SignIns(folder))
            view.desks.ask = lambda desk: DOWN
            handler = mock.Mock(view=view, _body=lambda _most: {"text": "a password"})
            handler._send = lambda status, body: (status, body)
            with mock.patch.object(deskview, "call", return_value=(200, {"via": "keys"})) as sent, mock.patch.object(deskview, "log"):
                who = {"role": "owner", "kind": "token", "key": "mine"}
                view.control_open, view.controls = 1, {"somebody else's": 1}
                self.assertEqual(deskview.Handler.type_in(handler, who)[0], 409)
                sent.assert_not_called()
                view.controls["mine"] = 1
                self.assertEqual(deskview.Handler.type_in(handler, who)[0], 200)
                self.assertIn(OLD.host, sent.call_args.args[0])

    def test_the_checks_read_is_of_the_desk_whose_window_it_is(self):
        with tempfile.TemporaryDirectory() as folder:
            view = deskview.View(self.config(always_on={"host": NEW.host}), deskview.SignIns(folder))
            view.desks.ask, view.is_check = lambda desk: DOWN, lambda _who: True
            view.check_until["key"] = (time.time() + 60, OLD)
            pins = []
            view.desk = lambda _path: (pins.append(view.desks.pins), (200, {"ok": True}))[1]
            handler = mock.Mock(view=view)
            deskview.Handler.check_get(handler, "/api/check/read", {}, {"key": "key"})
            self.assertEqual((pins, view.desks.pins), ([1], 0), "no other desk between the window and the read")

    def test_a_wheel_taken_whose_screen_never_opens_is_handed_back(self):
        """Else it would keep the view on that desk for good."""
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(deskview, "WHEEL_LEFT_SECONDS", 0.1), mock.patch.object(deskview, "log"):
            view = deskview.View(self.config(always_on={"host": NEW.host}), deskview.SignIns(folder))
            view.desks.ask = lambda desk: DOWN
            given = threading.Event()
            view.desk_post = lambda path, body: (given.set() if path == "/wheel/done" else None, (200, {}))[1]
            handler = mock.Mock(view=view)
            deskview.Handler.wheel_hold(handler, True, {}, {"role": "owner", "kind": "token", "key": "mine"})
            self.assertTrue(view.wheel_held)
            self.assertTrue(given.wait(5))
            self.assertFalse(view.wheel_held)

    def test_the_doctor_opens_the_new_desks_screens_as_the_view_does(self):
        tried = []

        def opens(user):
            tried.append(user)
            if user == "pilot":
                raise PermissionError("KasmVNC answered 401")
        found = deskview.doctor_kasm(NEW.host, SimpleNamespace(kasm_port=8444, kasm_dir="/kasm"), opens)
        self.assertEqual((tried, [(c["id"], c["ok"]) for c in found]), (["viewer", "pilot"], [("view", True), ("wheel", False)]))


if __name__ == "__main__":
    unittest.main()
