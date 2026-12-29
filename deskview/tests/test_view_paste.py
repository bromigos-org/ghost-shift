"""Paste into the desk at the wheel (deskview/static/view.js), run in Node
against a stand-in noVNC (tests/js/paste.mjs): the owner pasted a password
from their password manager into the desk's Chrome (the seat's Google
sign-in, 2026-12-08) and nothing arrived, because the page had no clipboard
handling and noVNC cancels every key on the screen. Now Ctrl+V / Cmd+V on the
screen and the Paste button type the text into the desk, key by key, over the
VNC socket alone: never to the view's API, never printed or stored. Skipped
where there is no Node; the static checks run everywhere."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "static")
MODIFIERS = [0xFFE1, 0xFFE2, 0xFFE3, 0xFFE4, 0xFFE7, 0xFFE8, 0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC]


def typed(text: str) -> list:
    """What the desk should get for `text`: every modifier let go, the text on its clipboard, then each key."""
    keys = []
    for ch in text:
        cp = ord(ch)
        keysym = 0xFF0D if cp == 0x0A else 0xFF09 if cp == 0x09 else cp if 0x20 <= cp <= 0x7E else 0x01000000 + cp
        keys += [["key", keysym, True], ["key", keysym, False]]
    return [["key", m, False] for m in MODIFIERS] + [["clipboard", text]] + keys


def read(name: str) -> str:
    with open(os.path.join(STATIC, name), encoding="utf-8") as handle:
        return handle.read()


class PasteStaticTest(unittest.TestCase):
    def test_the_page_has_the_paste_handlers(self):
        page = read("view.js")
        self.assertIn("document.addEventListener('paste'", page)
        self.assertIn("addEventListener('clipboard'", page)
        self.assertIn("clipboardPasteFrom(", page)
        self.assertIn("navigator.clipboard.readText()", page)
        self.assertIn("navigator.clipboard.writeText(", page)

    def test_the_typing_never_calls_the_api(self):
        page = read("view.js")
        start = page.index("// Paste into the desk, while the wheel is held")
        end = page.index("function holdWheel(")
        block = page[start:end]
        self.assertIn("never sent to this view's server API", block)
        code = re.sub(r"//[^\n]*", "", block)   # the code alone, not its comments
        self.assertNotRegex(code, r"\bapi\(|fetch\(|/api/|console\.|sessionStorage|localStorage")

    def test_the_button_and_its_box_are_on_the_page(self):
        html = read("index.html")
        self.assertRegex(html, r'id="paste"[^>]*\bhidden\b')
        self.assertRegex(html, r'id="paste"[^>]*data-hint="Types what\'s on your clipboard into the desk')
        self.assertRegex(html, r'id="paste-text"[^>]*type="password"')
        self.assertTrue(re.search(r'id="paste-box"[^>]*\bhidden\b', html))


@unittest.skipUnless(shutil.which("node"), "the page runs in Node here")
class PasteTest(unittest.TestCase):
    seen: dict = {}

    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, "novnc", "core"))
            shutil.copy(os.path.join(STATIC, "view.js"), os.path.join(root, "view.js"))
            shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
            with open(os.path.join(root, "package.json"), "w") as handle:
                json.dump({"type": "module"}, handle)
            done = subprocess.run(["node", os.path.join(HERE, "js", "paste.mjs"), "file://" + os.path.join(root, "view.js")],
                                  capture_output=True, text=True, timeout=60, cwd=root)
        finally:
            shutil.rmtree(root, ignore_errors=True)
        assert done.returncode == 0, done.stderr
        cls.seen = json.loads(done.stdout.strip().splitlines()[-1])

    def test_not_at_the_wheel_nothing_reaches_the_desk(self):
        s = self.seen
        self.assertFalse(s["view_ctrlv_stopped"], s)
        self.assertFalse(s["view_prevented"], s)
        self.assertEqual(s["view_sent"], [], s)
        self.assertTrue(s["paste_button_hidden_before"], s)

    def test_ctrl_v_on_the_screen_types_the_text_into_the_desk(self):
        s = self.seen
        self.assertTrue(s["keydown_capture"], "the key is caught before noVNC cancels it")
        self.assertEqual(s["control_url"], "control")
        self.assertFalse(s["paste_button_hidden_at_wheel"], s)
        self.assertTrue(s["ctrlv_stopped"], "Ctrl+V goes to the browser, not to the desk as a key")
        self.assertTrue(s["prevented"], s)
        # The trailing line break is dropped (it would submit the sign-in by itself); ö goes as a Unicode keysym.
        self.assertEqual(s["sent"], typed("Pa$$ wörd-7"))
        self.assertIn(["key", 0x010000F6, True], s["sent"])

    def test_a_paste_in_the_chat_stays_in_the_chat(self):
        s = self.seen
        self.assertFalse(s["chat_ctrlv_stopped"], s)
        self.assertFalse(s["chat_prevented"], s)
        self.assertEqual(s["chat_sent"], [], s)

    def test_the_button_types_the_clipboard_or_opens_the_box(self):
        s = self.seen
        self.assertEqual(s["button_sent"], typed("from the button"))
        self.assertTrue(s["box_shown"], "the read refused: the small box opens")
        self.assertEqual(s["box_sent_before"], [], s)
        self.assertEqual(s["box_sent"], typed("typed in the box"))
        self.assertTrue(s["box_hidden_after"], s)
        self.assertEqual(s["box_value_after"], "", "the box forgets the text")

    def test_the_desk_clipboard_reaches_the_owner(self):
        self.assertEqual(self.seen["written"], ["copied on the desk"])

    def test_handing_the_wheel_back_hides_the_button(self):
        self.assertTrue(self.seen["paste_button_hidden_after"])

    def test_the_pasted_text_never_reaches_the_server_logs_or_storage(self):
        s = self.seen
        self.assertGreater(s["requests"], 0, "the page did talk to its API")
        self.assertEqual(s["secret_in_requests"], [], s)
        self.assertEqual(s["secret_printed"], [], s)
        self.assertEqual(s["secret_stored"], [], s)


if __name__ == "__main__":
    unittest.main()
