"""VECTOR's seat, guided, in the live view's page (deskview/static/view.js;
docs/desk.md, "Signing the seat in" and "Take over and hand back"), run in
Node against a stand-in document and noVNC: the desk says its Google seat
is signed out, the page shows one step; an owner's one click takes over
(the desk is told, VECTOR pauses) and asks the desk once to open Google's
sign-in with the seat's address; once it is signed in the page says so and
waits for Done, which hands the wheel back and re-runs the desk's checks.
A member sees the step and is never given the wheel. Skipped where there
is no Node."""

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
class SeatStepTest(unittest.TestCase):
    def run_page(self, role: str) -> dict:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "novnc", "core"))
        shutil.copy(os.path.join(STATIC, "view.js"), os.path.join(root, "view.js"))
        shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
        with open(os.path.join(root, "package.json"), "w") as handle:
            json.dump({"type": "module"}, handle)
        done = subprocess.run(["node", os.path.join(HERE, "js", "seat.mjs"), "file://" + os.path.join(root, "view.js"), role],
                              capture_output=True, text=True, timeout=60, cwd=root)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_an_owner_takes_over_signs_in_and_hands_back(self):
        seen = self.run_page("owner")
        before, during, signed, after = seen["before"], seen["during"], seen["signed"], seen["after"]
        self.assertEqual((before["shown"], before["title"], before["go"]), (True, "Sign in ghost@example.org", True), seen)
        self.assertEqual((before["asked"], before["screens"], before["wheel"]), (0, ["view"], 0), "nothing taken before the click")
        self.assertEqual(during["wheel"], ["/api/wheel/take"], "the desk is told a person has the wheel")
        self.assertEqual(during["asked"], 1, f"the desk is asked once, not on every poll: {seen}")
        self.assertEqual((during["screens"], during["handback"]), (["control"], True), "the wheel, with Done and Couldn't do it")
        self.assertIn("password and the 2-step code", during["text"])
        self.assertEqual((signed["title"], signed["screens"], signed["asked"]), ("ghost@example.org is signed in", ["control"], 1),
                         "signed in: the wheel stays theirs until they hand it back")
        self.assertIn("Press Done", signed["text"])
        self.assertEqual((after["screens"], after["handback"]), (["view"], False), seen)
        self.assertEqual(after["wheel"][-1], ["/api/wheel/done", {"outcome": "done"}])
        self.assertTrue(after["rechecked"], "the hand-back re-runs the desk's checks")

    def test_a_member_sees_the_step_and_never_the_wheel(self):
        seen = self.run_page("member")
        self.assertEqual((seen["during"]["title"], seen["during"]["asked"], seen["during"]["screens"]), ("Sign in ghost@example.org", 0, ["view"]), seen)
        self.assertFalse(seen["before"]["go"])
        self.assertEqual(seen["during"]["wheel"], [])
        self.assertIn("An owner signs ghost@example.org in", seen["during"]["text"])


if __name__ == "__main__":
    unittest.main()
