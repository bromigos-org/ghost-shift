"""Type into the desk (docs/desk.md, "Type into the desk"): desk/typein.py
types with DevTools' Input.insertText into the tab in front, falls back to
xdotool with the text on its standard input, never types twice, and never
puts the text in an answer or a log line; deskd's `/type` route."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # scratch.py, from any folder
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import cdp  # noqa: E402
import deskd  # noqa: E402
import typein  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

SECRET = "hunter2-Ünïcode-🙂"


class Tab:
    """A DevTools page connection: the commands it was sent."""

    def __init__(self, refuse=""):
        self.sent, self.refuse = [], refuse

    def __call__(self, url):
        assert url == "ws://127.0.0.1:9222/devtools/page/A"
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def call(self, method, params=None, session=""):
        if method == self.refuse:
            raise cdp.CDPError("refused")
        self.sent.append((method, params))
        return {}


FRONT = lambda: {"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/A"}  # noqa: E731


class TypeIn(unittest.TestCase):
    def test_devtools_inserts_the_text_whole_into_the_tab_in_front(self):
        tab = Tab()
        devtools = lambda text, enter: typein.by_devtools(text, enter, front=FRONT, connect=tab)  # noqa: E731
        status, answer = typein.type_text(SECRET, False, devtools=devtools, keys=lambda *a: self.fail("no keystrokes"))
        self.assertEqual((status, answer), (200, {"ok": True, "via": "devtools"}))
        self.assertEqual(tab.sent, [("Input.insertText", {"text": SECRET})])
        status, answer = typein.type_text("123456", True, devtools=devtools, keys=lambda *a: self.fail("no keystrokes"))
        self.assertEqual(answer, {"ok": True, "via": "devtools", "enter": True})
        self.assertEqual([m for m, p in tab.sent[1:]], ["Input.insertText", "Input.dispatchKeyEvent", "Input.dispatchKeyEvent"])
        self.assertEqual(tab.sent[2][1]["key"], "Enter")

    def test_keystrokes_when_devtools_does_not_take_it_with_the_text_on_stdin(self):
        runs = []

        def run(args, **kw):
            runs.append((args, kw.get("input")))
            return subprocess.CompletedProcess(args, 0)
        no_tab = lambda text, enter: typein.by_devtools(text, enter, front=lambda: None)  # noqa: E731
        status, answer = typein.type_text(SECRET, True, devtools=no_tab, keys=lambda t, e: typein.by_keys(t, e, run=run, env={}))
        self.assertEqual((status, answer), (200, {"ok": True, "via": "keys", "enter": True}))
        (typed, given), (pressed, _none) = runs
        self.assertEqual(typed, ["xdotool", "type", "--clearmodifiers", "--delay", "12", "--file", "-"])
        self.assertEqual(given, SECRET, "on standard input")
        self.assertFalse(any(SECRET in " ".join(args) for args, _i in runs), "never on a command line")
        self.assertEqual(pressed, ["xdotool", "key", "--clearmodifiers", "Return"])

    def test_a_refused_insert_falls_back_to_keystrokes(self):
        refused = lambda text, enter: typein.by_devtools(text, enter, front=FRONT, connect=Tab(refuse="Input.insertText"))  # noqa: E731
        keys = []
        self.assertEqual(typein.type_text(SECRET, False, devtools=refused, keys=lambda t, e: keys.append(t) or True)[1]["via"], "keys")
        self.assertEqual(keys, [SECRET])

    def test_typed_once_even_when_enter_fails_after_it(self):
        tab = Tab(refuse="Input.dispatchKeyEvent")
        devtools = lambda text, enter: typein.by_devtools(text, enter, front=FRONT, connect=tab)  # noqa: E731
        keys = []
        status, answer = typein.type_text("123456", True, devtools=devtools, keys=lambda t, e: keys.append((t, e)) or True)
        self.assertEqual(answer, {"ok": True, "via": "devtools", "enter": True})
        self.assertEqual(keys, [("", True)], "Enter by keystroke; the text itself not again")

    def test_nothing_types_it(self):
        status, answer = typein.type_text(SECRET, False, devtools=lambda *a: False, keys=lambda *a: False)
        self.assertEqual(status, 502)
        self.assertNotIn(SECRET, json.dumps(answer))
        self.assertEqual(typein.type_text("x", False, devtools=lambda *a: (_ for _ in ()).throw(OSError()), keys=lambda *a: True)[1]["via"], "keys")

    def test_what_is_refused(self):
        for text, enter in (("", False), ("a" * 513, False), ("two\nlines", False), ("esc\x1b[0m", False), (None, False), ("ok", "yes")):
            status, answer = typein.type_text(text, enter, devtools=lambda *a: self.fail("never typed"), keys=lambda *a: self.fail("never typed"))
            self.assertEqual(status, 400, repr(text))
        self.assertEqual(typein.type_text("tab\there", False, devtools=lambda *a: True)[0], 200)


class StatusPort(unittest.TestCase):
    def test_the_route_answers_how_never_what(self):
        board = deskd.Board(mkdtemp(), deskd.Call(mkdtemp()))
        typed = []
        server = deskd.serve_status(board, "127.0.0.1", port=0, type_in=lambda text, enter: typed.append((text, enter)) or (200, {"ok": True, "via": "devtools"}))
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            request = urllib.request.Request(f"http://127.0.0.1:{port}/type", data=json.dumps({"text": SECRET, "enter": True}).encode(), method="POST")
            with urllib.request.urlopen(request, timeout=10) as answer:
                raw = answer.read().decode()
        self.assertEqual(json.loads(raw), {"ok": True, "via": "devtools"})
        self.assertEqual(typed, [(SECRET, True)])
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(SECRET, out.getvalue())
        self.assertNotIn(SECRET, json.dumps(board.status()) + json.dumps(board.replies(0)))
        bare = deskd.serve_status(board, "127.0.0.1", port=0)
        self.addCleanup(bare.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(bare.shutdown)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{bare.server_address[1]}/type", data=b'{"text": "x"}', method="POST"),
                                   timeout=10)
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
