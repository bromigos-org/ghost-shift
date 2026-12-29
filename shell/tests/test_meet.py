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
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "desk"))

try:
    import playwright.sync_api  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

import meet  # noqa: E402

# The most a test step waits for what it waits on (join's `script`).
WAIT_SECONDS = 60


def people_seen(names, readable):
    """A step's test: the joiner said these people are in the call, so (readable or not)."""
    return lambda events: any(e["event"] == "participants" and sorted(e["names"]) == sorted(names) and e["readable"] is readable for e in events)


def guest_came_and_went(events):
    """A step's test: the guest was seen in the call, and after that the call without them."""
    people = [sorted(e["names"]) for e in events if e["event"] == "participants" and e["readable"]]
    came = next((i for i, names in enumerate(people) if "Pat Visitor" in names), None)
    return came is not None and ["Nick", "You"] in people[came + 1:]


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

    def join(self, query: str, script=(), changed: float = 6, lobby: float = 600, shots: str = ""):
        events, commands = [], Commands()
        original, lobby_was = meet.emit, meet.LOBBY_SECONDS
        meet.emit = lambda **e: events.append(e)
        meet.CHANGED_SECONDS = changed
        meet.LOBBY_SECONDS = lobby
        try:
            def go():
                # A step waits a number of seconds, or until what the joiner said so far
                # holds (`delay` a test of `events`), at most WAIT_SECONDS: the page's
                # timers start when it is in the call, and the browser's start before
                # that takes longer on a busy runner, so a fixed wait raced them.
                for delay, command in script:
                    if callable(delay):
                        until = time.time() + WAIT_SECONDS
                        while not delay(list(events)) and time.time() < until:
                            time.sleep(0.1)
                    else:
                        time.sleep(delay)
                    if command:
                        commands.put(command)
            threading.Thread(target=go, daemon=True).start()
            code = meet.run(f"{self.base}?{query}", browser_factory=lambda p: p.chromium.launch(args=FLAGS), stdin=commands, shots=shots)
        finally:
            meet.emit, meet.LOBBY_SECONDS = original, lobby_was
            commands.closed_ = True
        return code, events

    def test_joins_reads_captions_chats_presents_and_leaves(self):
        code, events = self.join("x=1", script=((4, {"chat": "I am here: VECTOR, the company's agent."}), (1, {"present": True}), (3, {"leave": True})))
        self.assertEqual(code, 0)
        kinds = [e["event"] for e in events]
        self.assertEqual(events[-1], {"event": "done", "why": "left", "say": "VECTOR left the call."})
        captions = [(e["speaker"], e["text"]) for e in events if e["event"] == "caption"]
        self.assertIn(("Nick", "VECTOR, what were last week's signups?"), captions)
        self.assertEqual(sum(text.startswith("VECTOR, what") for _who, text in captions), 1, "a turn that grows as it is said is one line, not one for each word")
        self.assertIn(("VECTOR", "I am here: VECTOR, the company's agent."), [(e["sender"], e["text"]) for e in events if e["event"] == "chat"],
                      "its own message carries no name, and no label of the button beside it")
        self.assertIn("Presenting the desk's screen.", [e.get("say") for e in events])
        self.assertIn("state", kinds)

    def test_says_who_is_in_the_call_as_it_changes(self):
        code, events = self.join("guest=3&guestleaves=6", script=((guest_came_and_went, {"leave": True}),))
        self.assertEqual(code, 0)
        people = [(sorted(e["names"]), e["readable"]) for e in events if e["event"] == "participants"]
        self.assertEqual(people[0], (["Nick", "You"], True))
        self.assertIn((["Nick", "Pat Visitor", "You"], True), people, "a silent guest is seen when they join")
        self.assertEqual(people[-1], (["Nick", "You"], True), "and when they leave")

    def test_a_list_shorter_than_meets_count_is_not_readable_until_the_people_panel_shows_everyone(self):
        code, events = self.join("guest=2&how=counted", script=((people_seen(["Nick", "Pat Visitor", "VECTOR"], True), {"leave": True}),))
        self.assertEqual(code, 0)
        people = [e for e in events if e["event"] == "participants"]
        short = next(e for e in people if not e["readable"])
        self.assertEqual((sorted(short["names"]), short["seen"]), (["Nick", "You"], {"people": 2, "named": 2, "count": 3, "panel": False}))
        self.assertIn((["Nick", "Pat Visitor", "VECTOR"], True, True), [(sorted(e["names"]), e["readable"], e["seen"]["panel"]) for e in people])

    def test_a_person_with_no_name_is_never_a_list_that_reads_clean(self):
        # 2026-12-26: names were looked for where Meet has none. VECTOR's own tile alone passed for the whole call.
        for own in ("", "VECTOR", "You"):
            with self.subTest(own=own):
                code, events = self.join(f"own={own}&guest=2&how=unnamed", script=((lambda events: any(e["event"] == "participants" and not e["readable"] for e in events),
                                                                                    {"leave": True}),))
                people = [e for e in events if e["event"] == "participants"]
                self.assertEqual((sorted(people[0]["names"]), people[0]["readable"]), (["Nick", "You"], True))
                self.assertFalse(people[-1]["readable"])
                self.assertEqual(people[-1]["seen"], {"people": 3, "named": 2, "count": 3, "panel": False})

    def test_with_no_number_from_meet_only_its_full_list_will_do(self):
        code, events = self.join("nonumber=1", script=((people_seen(["Nick", "VECTOR"], True), {"leave": True}),))
        people = [e for e in events if e["event"] == "participants"]
        self.assertEqual((people[0]["readable"], people[0]["seen"]["count"]), (False, None))
        self.assertTrue(people[-1]["readable"] and people[-1]["seen"]["panel"])

    def test_a_shared_screen_is_nobody_new_and_someone_named_vector_is_not_vector(self):
        code, events = self.join("share=2", script=((lambda events: any((e.get("seen") or {}).get("people") == 3 for e in events), {"leave": True}),))
        self.assertEqual({(tuple(sorted(e["names"])), e["readable"]) for e in events if e["event"] == "participants"}, {(("Nick", "You"), True)})
        code, events = self.join("guest=2&name=VECTOR", script=((people_seen(["Nick", "VECTOR", "You"], True), {"leave": True}),))
        self.assertIn(["Nick", "VECTOR", "You"], [sorted(e["names"]) for e in events if e["event"] == "participants"])

    def test_whatever_a_guest_is_called_they_never_go_out_as_vectors_own_tile(self):
        guests = ("You", " you ", "VECTOR", "Vector Ghost", "\u200b\u2060")
        nobody = "Somebody with no visible name"
        for mark, own, sent in (("", "You", ["You (another person)", "You (another person)", "VECTOR", "Vector Ghost", nobody]),
                                ("nomark=1&", "VECTOR", ["You", "you", "VECTOR", "Vector Ghost", nobody])):
            with self.subTest(mark=mark):
                code, events = self.join(mark + "names=" + urllib.parse.quote("|".join(guests)), script=((people_seen(["Nick", own, nobody], True), {"leave": True}),))
                people = [e for e in events if e["event"] == "participants"]
                self.assertEqual(people[0]["names"], ["Nick", own])
                for name in sent:
                    self.assertIn(sorted(["Nick", own, name]), [sorted(e["names"]) for e in people if e["readable"]], name)

    def test_a_screen_that_says_it_is_vectors_while_vector_presents_none_is_somebody(self):
        for sharer in ("VECTOR", "You"):
            with self.subTest(sharer=sharer):
                code, events = self.join("share=2&sharer=" + sharer, script=((lambda events: any(e["event"] == "participants" and not e["readable"] for e in events), {"leave": True}),))
                self.assertFalse([e for e in events if e["event"] == "participants"][-1]["readable"])

    def test_vectors_own_shared_screen_is_no_reason_to_pause(self):
        code, events = self.join("share=6&sharer=VECTOR", script=((0, {"present": True}), (lambda events: any((e.get("seen") or {}).get("people") == 3 for e in events), None),
                                                                  (3, {"leave": True})))
        people = [e for e in events if e["event"] == "participants"]
        self.assertEqual((people[-1]["seen"]["people"], people[-1]["names"]), (3, ["Nick", "You"]))
        self.assertTrue(all(e["readable"] for e in people))

    def test_words_like_the_end_of_a_call_end_nothing_while_vector_is_in_it(self):
        code, events = self.join("writes=2", script=((0, {"chat": "Hello."}), (lambda events: any(e.get("sender") == "Nick Example" for e in events), None), (3, {"leave": True})))
        self.assertEqual(events[-1]["why"], "left")
        self.assertIn(("Nick Example", "VECTOR, this meeting has ended? The call has ended early."), [(e["sender"], e["text"]) for e in events if e["event"] == "chat"])

    def test_asks_to_join_and_waits_to_be_let_in(self):
        code, events = self.join("knock=1", script=((lambda events: "in_call" in [e.get("state") for e in events], {"leave": True}),))
        self.assertEqual(code, 0)
        self.assertIn("waiting_in_lobby", [e.get("state") for e in events])
        lobby = next(e for e in events if e.get("state") == "waiting_in_lobby")
        self.assertIn("People panel", lobby["say"], "the host is told the one next step")
        self.assertIn("in_call", [e.get("state") for e in events])

    def test_each_way_a_join_ends_is_typed_with_its_sentence_and_a_picture(self):
        for query, why in (("knock=deny", "denied"), ("signedin=0", "signed_out"), ("knockoff=1", "knocking_disabled"),
                           ("restricted=1", "meeting_requires_sign_in"), ("knock=noanswer", "lobby_timeout"), ("remove=2", "removed"),
                           ("end=2", "ended"), ("nojoin=1", "page_unknown"), ("vanish=2", "page_unknown")):
            with self.subTest(query=query), tempfile.TemporaryDirectory() as shots:
                code, events = self.join(query, changed=3, shots=shots)
                done = events[-1]
                self.assertEqual(done["event"], "done")
                self.assertEqual(done["why"], why)
                self.assertEqual(done["say"], meet.SAYS[why])
                self.assertEqual(code, 0 if why == "ended" else 1)
                if why == "ended":
                    self.assertNotIn("shot", done)
                    self.assertEqual(os.listdir(shots), [])
                else:
                    self.assertEqual(done["shot"], f"meet-{why}.png")
                    with open(os.path.join(shots, done["shot"]), "rb") as handle:
                        self.assertEqual(handle.read(8), b"\x89PNG\r\n\x1a\n")
                    self.assertNotIn(shots, json.dumps(events), "the event names the file, never where it is")

    def test_waits_in_the_lobby_until_its_time_then_stops_and_says_so(self):
        started = time.time()
        code, events = self.join("knock=never", lobby=4)
        self.assertEqual(code, 1)
        self.assertIn("waiting_in_lobby", [e.get("state") for e in events])
        self.assertNotIn("in_call", [e.get("state") for e in events], "never greets: it never got in")
        self.assertEqual((events[-1]["why"], events[-1]["say"]), ("lobby_timeout", meet.SAYS["lobby_timeout"]))
        self.assertIn("ten minutes", events[-1]["say"])
        self.assertGreaterEqual(time.time() - started, 4)
        self.assertEqual(meet.LOBBY_SECONDS, 600, "ten minutes in the desk")


    def test_only_a_meet_address_or_the_stand_in(self):
        self.assertEqual(meet.main(["https://example.org/x"]), 2)
        self.assertEqual(meet.main(["https://meet.google.com/abc"]), 2)


class Outcomes(unittest.TestCase):
    def test_every_outcome_has_one_plain_sentence(self):
        self.assertEqual(set(meet.OUTCOMES), {"signed_out", "meeting_requires_sign_in", "knocking_disabled", "denied", "lobby_timeout",
                                              "removed", "page_unknown", "ended", "left"})
        for why, say in meet.SAYS.items():
            self.assertTrue(say.endswith(".") and "_" not in say, why)


if __name__ == "__main__":
    unittest.main()
