"""Recognition and filing in the lead, with a recording stop dispatcher."""

import json
import os
import re
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
from ghostcoord import StopRequest  # noqa: E402
from test_lead import Base, Server, reading  # noqa: E402

TEXT = "Please stop GS-41, it keeps rewriting the wrong file."
PROMPT_MARK = "whether it asks to stop or to pause the work"
ROOM = "!dm-with-vector:example.org"


def stop_reading(order="stop", session="GS-41", quote="stop GS-41"):
    return {"order": order, "session": session, "quote": quote}


class StopFromChat(Base):
    def setUp(self):
        super().setUp()
        self.local_reported = self.settings.local_model
        self.local_stop = stop_reading()
        self.frontier_stop = stop_reading()
        self.local = lambda body: (200, json.dumps(self.local_stop if PROMPT_MARK in body["messages"][0]["content"] else reading()))
        self.frontier = lambda model, body: (200, json.dumps(self.frontier_stop if PROMPT_MARK in body["instructions"] else reading()))
        self.filed = []
        self.now = 1800000000.0
        self.app = self.make(stop_dispatch=self.record)
        self.workers = {}
        self.n = 0

    def make(self, settings=None, *, stop_dispatch=None):
        settings = settings or self.settings
        return lead.Lead(settings, lead.Gateway(settings), lead.Broker(settings),
                         lead.Log(settings.log_path, settings.max_log_bytes, self.lines.append),
                         clock=lambda: getattr(self, "now", 1800000000.0), stop_dispatch=stop_dispatch)

    def record(self, request):
        # Capture the lead's StopRequest contract. There is no live equivalent for this callable.
        # Every call is recorded, including repeats, so the fake cannot hide duplicate dispatch.
        self.assertIsInstance(request, StopRequest)
        self.assertRegex(request.request_id, r"^\$[!-~]{1,254}$")
        self.assertIn(request.order, ("stop", "pause"))
        self.assertRegex(request.session, r"^GS-[1-9][0-9]{0,8}$")
        self.assertIsInstance(request.text, str)
        self.assertIsInstance(request.quotes, tuple)
        self.assertEqual(len(request.quotes), 2)
        for quote in request.quotes:
            self.assertIsInstance(quote, str)
            self.assertTrue(quote.strip())
            self.assertLessEqual(len(quote), 300)
            self.assertIn(quote, request.text)
        self.filed.append(request)

    def say(self, text=TEXT, provenance="owner_verified", channel="brodec-dm", ref=None, *, app=None, in_channel=False):
        self.n += 1
        job = lead.Job(f"{self.n:032x}", lead.redact(text), provenance, channel, ref or f"$chat-{self.n}", in_channel=in_channel)
        return (app or self.app).process(job)

    def stop_reads(self):
        return [s for s in self.gateway.seen if PROMPT_MARK.encode() in s["body"]]

    def test_agreeing_readings_send_one_stop_with_both_quotes(self):
        self.local_stop = stop_reading(quote="Please stop GS-41")
        answer = self.say()
        self.assertEqual(answer["outcome"], "coordinated", answer)
        self.assertEqual(self.filed, [StopRequest("$chat-1", "stop", "GS-41", TEXT, ("stop GS-41", "Please stop GS-41"))])
        self.assertCountEqual([call["path"] for call in self.stop_reads()], ["/v1/chat/completions", "/v1/responses"])
        self.assertEqual(self.taken, [])

    def test_agreeing_readings_send_one_pause(self):
        self.local_stop = self.frontier_stop = stop_reading("pause", "GS-42", "pause gs-42")
        answer = self.say("Can you pause gs-42 until I look at it?")
        self.assertEqual(answer["outcome"], "coordinated", answer)
        (request,) = self.filed
        self.assertEqual((request.order, request.session), ("pause", "GS-42"))

    def test_the_same_id_is_filed_once(self):
        first = self.tell(TEXT, "$same-event")
        self.assertEqual(first["outcome"], "coordinated", first)
        self.assertEqual([request.request_id for request in self.filed], ["$same-event"])
        self.assertEqual(self.tell(TEXT, "$same-event"), first)
        self.assertEqual([request.request_id for request in self.filed], ["$same-event"])
        self.now += self.settings.repeat_window_seconds + 1
        restarted = self.make(stop_dispatch=self.record)
        again = self.tell(TEXT, "$same-event", app=restarted)
        self.assertEqual([request.request_id for request in self.filed], ["$same-event"])
        self.assertIn("Nothing more was filed", again["line"])
        self.assertEqual(self.tell(TEXT, "$another-event", app=restarted)["outcome"], "coordinated")
        self.assertEqual([request.request_id for request in self.filed], ["$same-event", "$another-event"])

    def test_the_same_id_is_filed_once_even_with_a_changed_action_or_target(self):
        ref = "$replayed-order"
        self.assertEqual(self.tell(TEXT, ref)["outcome"], "coordinated")
        self.assertEqual([request.request_id for request in self.filed], [ref])
        for order, session in (("pause", "GS-41"), ("stop", "GS-42")):
            with self.subTest(order=order, session=session):
                self.now += self.settings.repeat_window_seconds + 1
                restarted = self.make(stop_dispatch=self.record)
                words = f"{order} {session}"
                self.local_stop = self.frontier_stop = stop_reading(order, session, words)
                filed_before_replay = len(self.filed)
                replay = self.tell(words, ref, app=restarted)
                self.assertEqual([request.request_id for request in self.filed[filed_before_replay:]], [])
                self.assertIn("Nothing more was filed", replay["line"])

    def test_the_same_id_is_filed_once_when_the_dispatch_result_is_uncertain(self):
        def record_then_fail(request):
            self.record(request)
            raise OSError("dispatch result unavailable")

        app = self.make(stop_dispatch=record_then_fail)
        first = self.say(ref="$uncertain", app=app)
        self.assertEqual(first["outcome"], "kept")
        self.assertIn("could not confirm", first["line"])
        self.assertEqual([request.request_id for request in self.filed], ["$uncertain"])
        restarted = self.make(stop_dispatch=self.record)
        second = self.say(ref="$uncertain", app=restarted)
        self.assertEqual([request.request_id for request in self.filed], ["$uncertain"])
        self.assertIn("Nothing more was filed", second["line"])

    def test_nothing_is_sent_when_the_log_cannot_record_the_request_id(self):
        self.app.log.max_bytes = 0
        answer = self.say()
        self.assertEqual(answer["outcome"], "kept")
        self.assertIn("could not record the request ID", answer["line"])
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_when_the_readings_disagree(self):
        for local, frontier in ((stop_reading("pause"), stop_reading("stop")),                  # what to do
                                (stop_reading(session="GS-42"), stop_reading()),                # to which ghost
                                (stop_reading("none", None, ""), stop_reading()),               # one says it is no order
                                (stop_reading(quote="stop everything"), stop_reading()),        # a quote that is not the founder's words
                                (stop_reading(quote="rewriting the wrong file"), stop_reading()), # exact words outside the request
                                (stop_reading(), stop_reading(quote="stop GS-41 now")),
                                (None, stop_reading())):                                        # no local answer in the shape asked
            with self.subTest(local=local, frontier=frontier):
                self.local_stop = local if local is not None else {"order": "stop"}
                self.frontier_stop = frontier
                answer = self.say()
                self.assertEqual(answer["outcome"], "kept", answer)
                self.assertTrue(answer["line"].startswith("Nothing was stopped or paused"), answer["line"])
        self.assertEqual(self.filed, [])
        self.assertEqual(self.taken, [])

    def test_nothing_is_sent_when_both_name_a_ghost_the_words_do_not(self):
        self.local_stop = self.frontier_stop = stop_reading(session="GS-4", quote="stop GS-41")
        answer = self.say()
        self.assertEqual(answer["outcome"], "kept", answer)
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_when_both_pick_one_of_several_ghosts(self):
        self.say("Please stop GS-41 or GS-42.")
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_when_both_pick_one_of_several_actions(self):
        self.say("Please stop GS-41 or pause it.")
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_for_an_unrelated_stop_with_a_named_ghost_before(self):
        self.local_stop = self.frontier_stop = stop_reading(quote="Stop that rollout")
        self.tell("GS-41 is slow.", "$before")
        self.tell("Stop that rollout.", "$rollout")
        self.assertEqual(self.filed, [])

    def test_default_lead_has_no_chat_order_dispatch(self):
        # The normal session-store writer has no chat-order route (sessions/sessions.py WRITER_ROUTES).
        store = Server(self, lambda method, path, body: (404, b'{"error":{"code":"not_found"}}', "application/json"))
        settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=store.url, sessions_token_file=self.settings.broker_token_file)))
        default_lead = self.make(settings)
        answer = self.tell(TEXT, "$normal", app=default_lead)
        self.assertNotEqual(answer["outcome"], "coordinated")
        self.assertEqual(len(store.seen), 0)
        self.assertEqual(self.stop_reads(), [])

    def test_nothing_is_sent_on_one_reading(self):
        """The frontier's answer came from the local model's family: one reading, not two."""
        self.reported_model = lambda model: "hive"
        answer = self.say()
        self.assertEqual(answer["outcome"], "kept", answer)
        self.assertIn("I could not read that twice", answer["line"])
        self.assertEqual(self.filed, [])
        self.frontier = lambda model, body: (500, '{"error":"down"}')
        self.reported_model = lambda model: model
        answer = self.say()
        self.assertEqual(answer["outcome"], "kept", answer)
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_without_a_local_model_identity(self):
        # Base.answer_gateway omits the chat response's model field in this case.
        # Gateway.chat keeps the text with an empty identity (lead/lead.py:891).
        del self.local_reported
        self.say()
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_for_contextual_pause_without_a_local_model_identity(self):
        del self.local_reported
        self.local_stop = self.frontier_stop = stop_reading("pause", "GS-42", "Pause that")
        self.tell("GS-42 is rewriting the wrong file.", "$before-pause")
        self.tell("Pause that.", "$pause-without-model")
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_without_a_frontier_model_identity(self):
        self.reported_model = lambda model: ""
        self.say()
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_for_a_message_that_is_not_an_owners_verified_private_one(self):
        for provenance, channel in (("member_message", "brodec-dm"), ("owner_verified", "matrix"), ("owner_direction", "direction")):
            with self.subTest(provenance=provenance, channel=channel):
                self.say(provenance=provenance, channel=channel)
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [], "not read for an order at all")

    def test_nothing_is_sent_and_no_model_reads_it_without_a_ghosts_number(self):
        for text in ("stop that", "Stop filing tickets about the pricing page.", "How is GS-41 doing?"):
            with self.subTest(text=text):
                self.say(text)
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [])

    def test_two_readings_of_no_order_go_on_to_the_usual_reading(self):
        self.local_stop = self.frontier_stop = stop_reading("none", None, "")
        answer = self.say("Did GS-41 stop already?")
        self.assertNotEqual(answer["outcome"], "coordinated")
        self.assertEqual(self.filed, [])
        self.assertTrue([s for s in self.gateway.seen if PROMPT_MARK.encode() not in s["body"]], "the usual reading followed")

    # -- "stop that": the ghost the founder's message before named ----------------
    def tell(self, text, ref, provenance="owner_verified", channel="brodec-dm", room=ROOM, *, app=None):
        """Send the message through intake as the authenticated bridge would."""
        app = app or self.app
        if app not in self.workers:
            stop = threading.Event()
            worker = threading.Thread(target=app.work, args=(stop,), daemon=True)
            worker.start()
            self.addCleanup(worker.join, timeout=2)
            self.addCleanup(stop.set)
            self.workers[app] = worker
        data = {"text": text, "ref": ref, "provenance": provenance, "channel": channel, "received_at": "2026-12-25T10:00:00Z"}
        if room:
            data["room"] = room
        parsed = lead.parse_intake(json.dumps(data).encode())
        self.assertIsNotNone(parsed)
        return app.intake(parsed)

    def test_stop_that_files_for_the_one_ghost_the_message_before_named(self):
        self.local_stop = self.frontier_stop = stop_reading(quote="Stop that")
        self.tell("GS-41 keeps rewriting the wrong file.", "$before")
        answer = self.tell("Stop that.", "$that")
        self.assertEqual(answer["outcome"], "coordinated", answer)
        self.assertEqual(self.filed, [StopRequest("$that", "stop", "GS-41", "Stop that.", ("Stop that", "Stop that"))])
        reads = self.stop_reads()
        self.assertEqual(len(reads), 2)
        self.assertTrue(all(b"EARLIER MESSAGE" in read["body"] for read in reads), "both readings see the earlier message")

    def test_nothing_is_sent_for_stop_that_when_no_one_ghost_was_named_just_before(self):
        self.local_stop = self.frontier_stop = stop_reading(quote="Stop that")
        for n, (before, provenance, room) in enumerate((("GS-41 and GS-42 are both slow.", "owner_verified", ROOM),      # two ghosts
                                                        ("The pricing page is slow.", "owner_verified", ROOM),          # none
                                                        ("GS-41 is slow.", "member_message", ROOM),                     # not the founder's own
                                                        ("GS-41 is slow.", "owner_verified", "!other:example.org"))):    # another chat
            with self.subTest(before=before, provenance=provenance, room=room):
                self.app.chat_context = lead.ghostcoord.ChatContext()
                self.tell(before, f"$before-{n}", provenance=provenance, room=room)
                self.tell("Stop that.", f"$that-{n}")
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [], "no ghost to stop: not read for an order")

    def test_an_earlier_message_counts_only_within_the_window(self):
        context = lead.ghostcoord.ChatContext()
        before = lead.Job("a" * 32, "GS-41 is slow.", "owner_verified", "brodec-dm", "$old", room=ROOM)
        now = lead.Job("b" * 32, "Stop that.", "owner_verified", "brodec-dm", "$now", room=ROOM)
        context.note(before, 1000.0)
        context.note(now, 1000.0 + lead.ghostcoord.CONTEXT_SECONDS + 1)
        self.assertIsNone(context.before(now, 1000.0 + lead.ghostcoord.CONTEXT_SECONDS + 1))
        context = lead.ghostcoord.ChatContext()
        context.note(before, 2000.0)
        context.note(now, 2010.0)
        self.assertEqual(context.before(now, 2010.0), ("GS-41 is slow.", "GS-41"))

    def test_nothing_is_sent_for_stop_that_when_the_message_just_before_names_no_ghost(self):
        """Only the message just before counts: an older one that named a ghost is no context."""
        self.local_stop = self.frontier_stop = stop_reading(quote="Stop that")
        self.tell("GS-41 is slow.", "$first")
        self.tell("The pricing page is slow.", "$between")
        self.tell("Stop that.", "$that")
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [])

    def test_a_message_no_longer_kept_has_no_context(self):
        """Evicted from the kept messages (or never noted): a later message never stands in for its context."""
        context = lead.ghostcoord.ChatContext()
        now = lead.Job("b" * 32, "Stop that.", "owner_verified", "brodec-dm", "$now", room=ROOM)
        context.note(now, 1000.0)
        for n in range(lead.ghostcoord.CONTEXT_KEPT):
            context.note(lead.Job(f"{n:032x}", "GS-41 is slow.", "owner_verified", "brodec-dm", f"$later-{n}", room=ROOM), 1001.0)
        self.assertIsNone(context.before(now, 1002.0))
        never = lead.Job("c" * 32, "Stop that.", "owner_verified", "brodec-dm", "$never", room=ROOM)
        self.assertIsNone(context.before(never, 1002.0))

    def test_nothing_is_sent_when_both_readings_of_stop_that_name_another_ghost(self):
        self.local_stop = self.frontier_stop = stop_reading(session="GS-42", quote="Stop that")
        self.tell("GS-41 keeps rewriting the wrong file.", "$before")
        answer = self.tell("Stop that.", "$that")
        self.assertEqual(answer["outcome"], "kept", answer)
        self.assertEqual(self.filed, [])

    # -- the same private chat, as the bridge says it ---------------------------
    def test_nothing_is_sent_without_a_room_for_context(self):
        """No room id on either message: the lead cannot tell they came from the same chat, so "that" names no ghost.
        Two messages from different chats that both lack a room would otherwise look like one empty room."""
        self.local_stop = self.frontier_stop = stop_reading(quote="Stop that")
        for n, (before_room, that_room) in enumerate(((None, None), (ROOM, None), (None, ROOM))):
            with self.subTest(before_room=before_room, that_room=that_room):
                self.app.chat_context = lead.ghostcoord.ChatContext()
                self.tell("GS-41 keeps rewriting the wrong file.", f"$before-{n}", room=before_room)
                self.tell("Stop that.", f"$that-{n}", room=that_room)
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [], "no ghost to stop: not read for an order")
        context = lead.ghostcoord.ChatContext()
        one = lead.Job("a" * 32, "GS-41 is slow.", "owner_verified", "brodec-dm", "$in-one-chat")
        other = lead.Job("b" * 32, "Stop that.", "owner_verified", "brodec-dm", "$in-another-chat")
        context.note(one, 1000.0)
        context.note(other, 1001.0)
        self.assertIsNone(context.before(other, 1001.0))

    def test_nothing_is_sent_when_a_malformed_ghost_has_context(self):
        """"Stop GS-41backup" names no ghost as a whole token, but it is no "stop that" either: it never takes GS-42 from the
        message just before. Nothing is read for an order and nothing is sent; the founder is told to say the number."""
        self.local_stop = self.frontier_stop = stop_reading(session="GS-42", quote="Stop")
        for n, text in enumerate(("Stop GS-41backup", "Stop GS-41-b now", "stop GS 41", "Pause GS41.", "stop XGS-41", "Stop GS-0",
                                  "Stop GS-41backup and GS-42", "Stop xgs-41", "Stop GS-41\u00e9")):
            with self.subTest(text=text):
                self.app.chat_context = lead.ghostcoord.ChatContext()
                self.tell("GS-42 keeps rewriting the wrong file.", f"$before-{n}")
                answer = self.tell(text, f"$that-{n}")
                self.assertEqual(answer["outcome"], "kept", answer)
                self.assertIn("Nothing was stopped or paused", answer["line"])
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [])

    def test_nothing_is_sent_when_the_earlier_message_has_a_malformed_ghost(self):
        self.local_stop = self.frontier_stop = stop_reading(quote="Stop that")
        self.tell("GS-41 and GS-42backup are slow.", "$before")
        self.tell("Stop that.", "$that")
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [])

    # -- the words, read whole ----------------------------------------------
    def test_nothing_is_sent_for_a_quote_longer_than_asked(self):
        """A true beginning of 300 characters with words after it the founder never wrote: never cut to fit."""
        text = "Stop GS-41. " + "It keeps rewriting the wrong file again and again. " * 7
        self.assertGreater(len(text), 300)
        self.frontier_stop = stop_reading(quote=text[:300] + " and GS-42 too")
        self.local_stop = stop_reading(quote="Stop GS-41")
        answer = self.say(text)
        self.assertEqual(answer["outcome"], "kept", answer)
        self.assertEqual(self.filed, [])

    def test_nothing_is_sent_when_a_quote_overlaps_redacted_words(self):
        self.frontier_stop = stop_reading(quote="Please stop GS-41; [REDACTED]")
        with patch.object(lead, "_SECRETS", ((re.compile("omitted phrase"), "[REDACTED]"),)):
            self.say("Please stop GS-41; omitted phrase.")
        self.assertEqual(self.filed, [])

    def test_nothing_is_read_for_words_that_only_hold_an_order_or_a_ghost_inside_another(self):
        for text in ("Update the stopwatch for GS-41backup", "Check the endpoint of GS-41", "Holding GS-41-b for now", "Stop GS-41backup"):
            with self.subTest(text=text):
                self.say(text)
        self.assertEqual(self.filed, [])
        self.assertEqual(self.stop_reads(), [])

if __name__ == "__main__":
    unittest.main()
