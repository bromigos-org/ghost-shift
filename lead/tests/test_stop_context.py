"""The two safety steps of a chat stop, each on its own: explicit-ID
recognition (`explicit_ghosts`) reads only the words, and contextual
resolution (`ChatContext.preceding`, then `context_ghost`) finds the message
just before and the one ghost it names. The lead's end-to-end behaviour is in
test_stopping.py."""

import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
from ghostcoord import CONTEXT_KEPT, CONTEXT_SECONDS, ChatContext, context_ghost, explicit_ghosts  # noqa: E402

ROOM = "!dm-with-vector:example.org"
OTHER_ROOM = "!other:example.org"
# Words that hold something shaped like a ghost's number that is not one as a whole token.
MALFORMED = ("GS-41backup is slow", "GS-41-b is slow", "XGS-41 is slow", "xgs-41 is slow", "GS 41 is slow", "GS41 is slow",
             "GS-0 is slow", "GS_41 is slow", "GS-41é is slow", "GS-41 and GS-42backup are slow")


def job(ref, text, *, room=ROOM, provenance="owner_verified"):
    return lead.Job(hashlib.md5(ref.encode()).hexdigest(), text, provenance, "brodec-dm", ref, room=room)


class ExplicitRecognition(unittest.TestCase):
    """No chat context: only the words."""

    def test_whole_references_are_read_in_order_once_each(self):
        self.assertEqual(explicit_ghosts("stop GS-41"), ["GS-41"])
        self.assertEqual(explicit_ghosts("gs-41, then GS-7, then gs-41 again"), ["GS-41", "GS-7"])
        self.assertEqual(explicit_ghosts("(GS-41)."), ["GS-41"])

    def test_words_without_a_ghost_name_none(self):
        self.assertEqual(explicit_ghosts("stop that"), [])
        self.assertEqual(explicit_ghosts("the pricing page is slow"), [])

    def test_a_malformed_reference_is_no_reading_at_all(self):
        for words in MALFORMED:
            with self.subTest(words=words):
                self.assertIsNone(explicit_ghosts(words))


class ContextGhost(unittest.TestCase):
    """The earlier message's words, already found: which one ghost they name."""

    def test_exactly_one_ghost_is_the_context(self):
        self.assertEqual(context_ghost("GS-41 keeps rewriting the wrong file."), "GS-41")
        self.assertEqual(context_ghost("gs-41 is slow, gs-41 again"), "GS-41")

    def test_none_or_several_ghosts_are_no_context(self):
        for words in ("The pricing page is slow.", "GS-41 and GS-42 are both slow.", ""):
            with self.subTest(words=words):
                self.assertIsNone(context_ghost(words))

    def test_a_malformed_reference_lends_no_ghost(self):
        """"GS-41 and GS-42backup": the one whole reference is not borrowed while another is malformed."""
        for words in MALFORMED:
            with self.subTest(words=words):
                self.assertIsNone(context_ghost(words))


class PrecedingContext(unittest.TestCase):
    """Finding the message just before: no ghost's number is read here."""

    def test_the_message_just_before_in_the_same_room(self):
        context = ChatContext()
        context.note(job("$a", "GS-41 is slow."), 1000.0)
        context.note(job("$b", "The pricing page is slow."), 1001.0)
        now = job("$c", "Stop that.")
        context.note(now, 1002.0)
        self.assertEqual(context.preceding(now, 1002.0), "The pricing page is slow.")
        self.assertIsNone(context.before(now, 1002.0), "an older message that named a ghost is no context")

    def test_words_are_given_whatever_ghosts_they_name(self):
        context = ChatContext()
        context.note(job("$a", "GS-41backup and GS-42 are slow."), 1000.0)
        now = job("$b", "Stop that.")
        context.note(now, 1001.0)
        self.assertEqual(context.preceding(now, 1001.0), "GS-41backup and GS-42 are slow.")
        self.assertIsNone(context.before(now, 1001.0))

    def test_another_room_is_skipped_not_taken(self):
        context = ChatContext()
        context.note(job("$a", "GS-41 is slow."), 1000.0)
        context.note(job("$b", "GS-42 is slow.", room=OTHER_ROOM), 1001.0)
        now = job("$c", "Stop that.")
        context.note(now, 1002.0)
        self.assertEqual(context.preceding(now, 1002.0), "GS-41 is slow.")
        self.assertEqual(context.before(now, 1002.0), ("GS-41 is slow.", "GS-41"))

    def test_nothing_before_outside_the_window_or_not_kept(self):
        context = ChatContext()
        context.note(job("$a", "GS-41 is slow."), 1000.0)
        late = job("$b", "Stop that.")
        context.note(late, 1000.0 + CONTEXT_SECONDS + 1)
        self.assertIsNone(context.preceding(late, 1000.0 + CONTEXT_SECONDS + 1))
        self.assertIsNone(context.preceding(job("$never", "Stop that."), 1001.0), "a message never noted has no context")
        first = job("$first", "Stop that.")
        context = ChatContext()
        context.note(first, 2000.0)
        for n in range(CONTEXT_KEPT):
            context.note(job(f"$later-{n}", "GS-41 is slow."), 2001.0)
        self.assertIsNone(context.preceding(first, 2002.0), "evicted: a later message never stands in for it")

    def test_the_first_message_has_nothing_before_it(self):
        context = ChatContext()
        now = job("$a", "Stop that.")
        context.note(now, 1000.0)
        self.assertIsNone(context.preceding(now, 1000.0))

    def test_messages_that_are_not_the_founders_own_are_not_kept(self):
        context = ChatContext()
        context.note(job("$a", "GS-41 is slow.", provenance="member_message"), 1000.0)
        now = job("$b", "Stop that.")
        context.note(now, 1001.0)
        self.assertIsNone(context.preceding(now, 1001.0))


if __name__ == "__main__":
    unittest.main()
