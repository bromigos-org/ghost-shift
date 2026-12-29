"""The live view's screen in the page (deskview/static/view.js), run in Node
against a stand-in noVNC (tests/js/): taking the wheel swaps the view's
screen for the control one and nothing else. noVNC says a screen closed
later, as an event; an old screen's close must never take the new one with
it, show "not running", or open a second control socket (the owner on
desk-northwind, 2026-12-08: the wheel closed within two seconds, again and
again). Skipped where there is no Node."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "static")


@unittest.skipUnless(shutil.which("node"), "the page runs in Node here")
class WheelTest(unittest.TestCase):
    def run_page(self, script: str = "wheel.mjs", *args: str):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "novnc", "core"))
        shutil.copy(os.path.join(STATIC, "view.js"), os.path.join(root, "view.js"))
        shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
        with open(os.path.join(root, "package.json"), "w") as handle:
            json.dump({"type": "module"}, handle)
        done = subprocess.run(["node", os.path.join(HERE, "js", script), "file://" + os.path.join(root, "view.js"), *args],
                              capture_output=True, text=True, timeout=60, cwd=root)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_taking_the_wheel_keeps_one_control_screen_open(self):
        seen = self.run_page()
        self.assertEqual(seen["before"], 1, "the view's screen, once signed in")
        self.assertEqual(seen["open"], ["control"], seen)
        self.assertEqual(seen["made"], 2, f"one view screen, then one control screen, never a second: {seen}")
        self.assertFalse(seen["away_shown"], "the desk is up: never 'not running' after the switch")

    def test_a_screen_the_desk_drops_still_says_so_and_comes_back(self):
        seen = self.run_page()
        self.assertTrue(seen["dropped_away_shown"], seen)
        self.assertEqual(seen["after_drop_open"], ["control"], f"connected again, still at the wheel: {seen}")
        self.assertFalse(seen["after_drop_away_shown"], seen)


class OverlayTest(WheelTest):
    """2026-12-24: the owner came to sign the seat in, the desk ran, and the page said for minutes that it did not:
    those words stood there whenever there was no picture, whatever the desk said."""
    IDLE = {"state": "ready", "service": True, "in_call": False, "issue": 0, "repo": "", "date": "", "seat": "signed_out", "mode": "call"}
    test_taking_the_wheel_keeps_one_control_screen_open = test_a_screen_the_desk_drops_still_says_so_and_comes_back = None

    def says(self, *steps: dict) -> list:
        return self.run_page("overlay.mjs", json.dumps(steps))

    def test_a_desk_that_runs_is_never_called_not_running(self):
        for rfb in ("nothing", "credentialsrequired", "disconnect"):
            with self.subTest(screen=rfb):
                soon, late, back = self.says({"desk": self.IDLE, "rfb": rfb, "wait": 4}, {"desk": self.IDLE, "rfb": rfb, "wait": 12},
                                             {"desk": self.IDLE, "wait": 45})
                self.assertEqual((soon["shown"], soon["title"]), (True, "Connecting to the desk's screen"))
                self.assertEqual((late["shown"], late["title"]), (True, "The desk is running, but its screen does not answer"))
                self.assertIn("Check the desk", late["text"])
                self.assertEqual((back["shown"], back["open"]), (False, 1), "it connects by itself, also after a server that never greeted")

    def test_a_desk_that_is_away_says_so_and_who_starts_it(self):
        for desk, title, words in (({"state": "away"}, "VECTOR's desk is not running", "Start it from the Desk workflow."),
                                   ({"state": "away", "always_on": True}, "VECTOR's desk does not answer", "It is always on")):
            with self.subTest(desk=desk):
                away, up = self.says({"desk": desk, "wait": 20}, {"desk": self.IDLE, "wait": 20})
                self.assertEqual((away["shown"], away["title"], away["made"]), (True, title, 0))
                self.assertIn(words, away["text"])
                self.assertFalse(up["shown"], up)
                self.assertEqual(up["call"], "Between calls")

    def test_nothing_is_claimed_before_the_view_has_answered(self):
        (seen,) = self.says({"desk": None, "wait": 5})
        self.assertEqual((seen["shown"], seen["title"], seen["made"]), (True, "", 0), "the page's own first words stay")
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as handle:
            self.assertIn("""<b id="away-title">Looking for VECTOR's desk</b>""", handle.read())

    def test_a_dropped_screen_connects_again_and_the_wait_counts_from_the_drop(self):
        first, dropped = self.says({"desk": self.IDLE, "wait": 40}, {"desk": self.IDLE, "rfb": "nothing", "drop": True, "wait": 6})
        self.assertFalse(first["shown"])
        self.assertEqual((dropped["shown"], dropped["title"]), (True, "Connecting to the desk's screen"))


if __name__ == "__main__":
    unittest.main()
