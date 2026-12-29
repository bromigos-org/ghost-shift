"""VECTOR's voice in the call (desk/voice.py): utterances cut by their
energy, a talker over VECTOR detected, the microphone open only while it
speaks and shut the moment someone talks over it, and the delay from the end
of a question to the first sound measured."""

from __future__ import annotations

import math
import os
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "desk"))

import voice  # noqa: E402

FRAME = voice.RATE * voice.FRAME_MS // 1000


def tone(ms: int, level: int = 4000) -> list:
    out = []
    for n in range(ms // voice.FRAME_MS):
        out.append(b"".join(struct.pack("<h", int(level * math.sin(2 * math.pi * 220 * (n * FRAME + i) / voice.RATE))) for i in range(FRAME)))
    return out


def quiet(ms: int) -> list:
    return [b"\x00\x00" * FRAME for _ in range(ms // voice.FRAME_MS)]


class Segments(unittest.TestCase):
    def run_frames(self, frames):
        seg = voice.Segmenter()
        done, talking = [], []
        for frame in frames:
            utterance, now = seg.feed(frame)
            talking.append(now)
            if utterance:
                done.append(utterance)
        return done, talking

    def test_an_utterance_ends_after_its_silence(self):
        done, _ = self.run_frames(quiet(300) + tone(900) + quiet(voice.END_SILENCE_MS + 60))
        self.assertEqual(len(done), 1)
        self.assertGreaterEqual(len(done[0]) // (2 * FRAME) * voice.FRAME_MS, 900)

    def test_a_click_is_not_speech_and_two_questions_are_two(self):
        done, _ = self.run_frames(tone(90) + quiet(900) + tone(600) + quiet(700) + tone(600) + quiet(700))
        self.assertEqual(len(done), 2)

    def test_someone_talking_is_seen_within_barge_in(self):
        _done, talking = self.run_frames(quiet(300) + tone(400))
        first = talking.index(True)
        self.assertLessEqual((first - 300 // voice.FRAME_MS + 1) * voice.FRAME_MS, voice.BARGE_IN_MS + voice.FRAME_MS)

    def test_a_wav(self):
        raw = voice.wav(b"\x00\x00" * 160)
        self.assertEqual(raw[:4], b"RIFF")


class Speaking(unittest.TestCase):
    def test_the_microphone_is_open_only_while_it_speaks_and_shuts_when_talked_over(self):
        muted = []
        home = self.enterContext(tempfile.TemporaryDirectory())
        v = voice.Voice({"grant": "g" * 43, "url": "http://127.0.0.1:1"}, "vector", {"HOME": home}, lambda *a: None, muted.append)
        player = mock.Mock()
        player.poll.return_value = None
        with mock.patch.object(voice.subprocess, "Popen", return_value=player), mock.patch.object(voice.threading, "Thread"):
            v.heard_at = time.time() - 0.4
            self.assertTrue(v.play(b"RIFF....", "acknowledgement")["ok"])
            self.assertIn(False, muted, "unmuted to speak")
            v.interrupt()
        player.terminate.assert_called_once()
        self.assertEqual(muted[-1], True, "muted again at once")
        self.assertIsNone(v.playing)
        (seconds, what), = v.timings
        self.assertEqual(what, "acknowledgement")
        self.assertGreaterEqual(seconds, 0.4)

    def test_addressed_by_name(self):
        for text in ("VECTOR, what were signups?", "Vector can you pull that up", "hey victor"):
            self.assertTrue(voice.ADDRESSED.search(text), text)
        self.assertFalse(voice.ADDRESSED.search("the vectored thrust"))


if __name__ == "__main__":
    unittest.main()
