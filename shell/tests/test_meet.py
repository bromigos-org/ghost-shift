"""VECTOR in the call (desk/meet.py; docs/desk.md, "In the call"), against
the stand-in meeting page (desk/standin/meet.html): it joins, turns
captions on and reads them, writes in the chat, presents, leaves; and it
stops and says why when it is not signed in, refused, removed, when the call
ends, and when the page is not one it knows. Needs Playwright and its
headless Chromium (the media kit); skipped without them unless
SHELL_MEDIA_E2E_REQUIRED is set."""

from __future__ import annotations

import functools
import http.server
import io
import json
import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "desk"))

try:
    import playwright.sync_api  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

import meet  # noqa: E402

FLAGS = ["--auto-select-desktop-capture-source=Entire screen", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]


class Commands(io.StringIO):
    """stdin for the joiner: lines added while it runs."""

    def __init__(self):
        super().__init__()
        self.lines: list = []
        self.closed_ = False

    def put(self, command: dict) -> None:
        self.lines.append(json.dumps(command) + "\n")

    def __iter__(self):
        while not self.closed_:
            if self.lines:
                yield self.lines.pop(0)
            else:
                time.sleep(0.1)


@unittest.skipUnless(HAVE or os.environ.get("SHELL_MEDIA_E2E_REQUIRED"), "needs Playwright (the media kit)")
class InTheCall(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=os.path.join(ROOT, "desk", "standin"))
        handler.log_message = lambda *a: None
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/meet.html"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def join(self, query: str, script=(), changed: float = 6):
        events, commands = [], Commands()
        original = meet.emit
        meet.emit = lambda **e: events.append(e)
        meet.CHANGED_SECONDS = changed
        try:
            def go():
                for delay, command in script:
                    time.sleep(delay)
                    commands.put(command)
            threading.Thread(target=go, daemon=True).start()
            code = meet.run(f"{self.base}?{query}", browser_factory=lambda p: p.chromium.launch(args=FLAGS), stdin=commands)
        finally:
            meet.emit = original
            commands.closed_ = True
        return code, events

    def test_joins_reads_captions_chats_presents_and_leaves(self):
        code, events = self.join("x=1", script=((4, {"chat": "I am here: VECTOR, the company's agent."}), (1, {"present": True}), (3, {"leave": True})))
        self.assertEqual(code, 0)
        kinds = [e["event"] for e in events]
        self.assertEqual(events[-1], {"event": "done", "why": "left", "say": "VECTOR left the call."})
        captions = [(e["speaker"], e["text"]) for e in events if e["event"] == "caption"]
        self.assertIn(("Nick", "VECTOR, what were last week's signups?"), captions)
        self.assertIn(("VECTOR", "I am here: VECTOR, the company's agent."), [(e["sender"], e["text"]) for e in events if e["event"] == "chat"])
        self.assertIn("Presenting the desk's screen.", [e.get("say") for e in events])
        self.assertIn("state", kinds)

    def test_says_who_is_in_the_call_as_it_changes(self):
        code, events = self.join("guest=3&guestleaves=6", script=((9, {"leave": True}),))
        self.assertEqual(code, 0)
        people = [(sorted(e["names"]), e["readable"]) for e in events if e["event"] == "participants"]
        self.assertEqual(people[0], (["Nick", "You"], True))
        self.assertIn((["Nick", "Pat Visitor", "You"], True), people, "a silent guest is seen when they join")
        self.assertEqual(people[-1], (["Nick", "You"], True), "and when they leave")

    def test_a_list_shorter_than_meets_count_is_not_readable(self):
        code, events = self.join("hiddenguest=3", script=((6, {"leave": True}),))
        self.assertEqual(code, 0)
        self.assertIn((["Nick", "You"], False), [(sorted(e["names"]), e["readable"]) for e in events if e["event"] == "participants"])

    def test_asks_to_join_and_waits_to_be_let_in(self):
        code, events = self.join("knock=1", script=((5, {"leave": True}),))
        self.assertEqual(code, 0)
        self.assertIn("waiting", [e.get("state") for e in events])
        self.assertIn("in_call", [e.get("state") for e in events])

    def test_refused_not_signed_in_removed_ended_and_a_changed_page_each_stop_with_a_reason(self):
        for query, why in (("knock=deny", "denied"), ("signedin=0", "not_signed_in"), ("remove=2", "removed"), ("end=2", "ended"),
                           ("nojoin=1", "page_changed"), ("vanish=2", "page_changed")):
            with self.subTest(query=query):
                code, events = self.join(query, changed=3)
                self.assertEqual(events[-1]["event"], "done")
                self.assertEqual(events[-1]["why"], why)
                self.assertTrue(events[-1]["say"])
                self.assertEqual(code, 0 if why == "ended" else 1)

    def test_only_a_meet_address_or_the_stand_in(self):
        self.assertEqual(meet.main(["https://example.org/x"]), 2)
        self.assertEqual(meet.main(["https://meet.google.com/abc"]), 2)


if __name__ == "__main__":
    unittest.main()
