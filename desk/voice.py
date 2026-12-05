#!/usr/bin/env python3
"""VECTOR's voice in the call (docs/desk.md, "Voice"), on the lab's own speech
models through the desk's media grant (the broker's /v1/media/stt, Whisper,
and /v1/media/tts, Qwen3-TTS in VECTOR's designed voice).

The desk's audio is two PulseAudio devices of its own: Chrome plays the call
into the null sink `meet_out`, whose monitor VECTOR hears; VECTOR speaks into
the null sink `vector_voice`, whose monitor is remapped as the source
`vector_mic`, Chrome's microphone. Nothing is played or recorded anywhere
else.

    hear   the call's audio, 16 kHz mono, cut into utterances by its energy
           (an utterance ends after END_SILENCE_MS of quiet), each one read by
           Whisper. Text that names VECTOR is a turn; the rest is the call's
           words, information only.
    speak  a line in VECTOR's voice: the microphone is unmuted in Meet only
           while it plays, and the moment someone talks over it (speech on
           the call for BARGE_IN_MS), it stops and the microphone is muted.
    ack    when addressed, a short acknowledgement made in advance is played
           at once, so the first sound comes within a second while the brain
           thinks.

Standard library only; `parec` and `paplay` (pulseaudio-utils) do the audio.
"""

from __future__ import annotations

import array
import io
import json
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import wave

RATE = 16000
FRAME_MS = 30
END_SILENCE_MS = 600
MIN_SPEECH_MS = 250
MAX_UTTERANCE_S = 25
BARGE_IN_MS = 300
SINK, VOICE_SINK, MIC = "meet_out", "vector_voice", "vector_mic"


def setup_devices(env: dict) -> list:
    """The desk's own audio devices (the PulseAudio started for the desk):
    Chrome's speakers and microphone, and nothing of anyone's machine."""
    steps = [["pactl", "load-module", "module-null-sink", f"sink_name={SINK}", "sink_properties=device.description=Meet_out"],
             ["pactl", "load-module", "module-null-sink", f"sink_name={VOICE_SINK}", "sink_properties=device.description=VECTOR_voice"],
             ["pactl", "load-module", "module-remap-source", f"master={VOICE_SINK}.monitor", f"source_name={MIC}",
              "source_properties=device.description=VECTOR_mic"],
             ["pactl", "set-default-sink", SINK], ["pactl", "set-default-source", MIC]]
    failed = []
    for step in steps:
        if subprocess.run(step, env=env, capture_output=True, timeout=10).returncode != 0:
            failed.append(" ".join(step[:3]))
    return failed


def rms(frame: bytes) -> float:
    samples = array.array("h", frame)
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class Segmenter:
    """Cuts a stream of 16-bit mono frames into utterances by energy: speech
    is a frame louder than the noise floor by a margin; an utterance ends
    after END_SILENCE_MS of quiet. Deterministic, so it is tested on its own."""

    def __init__(self, threshold: float = 500.0):
        self.threshold = threshold
        self.floor = 0.0
        self.frames: list = []
        self.speech_ms = 0
        self.silence_ms = 0
        self.talking_ms = 0      # consecutive speech, for barge-in

    def feed(self, frame: bytes) -> tuple[bytes | None, bool]:
        """(an utterance that just ended, or None; whether someone is
        talking right now, for at least BARGE_IN_MS)."""
        level = rms(frame)
        loud = level > max(self.threshold, self.floor * 3)
        if not loud and not self.frames:
            # The room's own noise, learnt from the quiet between utterances only.
            self.floor = 0.95 * self.floor + 0.05 * level if self.floor else level
        self.talking_ms = self.talking_ms + FRAME_MS if loud else 0
        if loud or self.frames:
            self.frames.append(frame)
            if loud:
                self.speech_ms += FRAME_MS
                self.silence_ms = 0
            else:
                self.silence_ms += FRAME_MS
        done = None
        too_long = len(self.frames) * FRAME_MS >= MAX_UTTERANCE_S * 1000
        if self.frames and (self.silence_ms >= END_SILENCE_MS or too_long):
            if self.speech_ms >= MIN_SPEECH_MS:
                done = b"".join(self.frames)
            self.frames, self.speech_ms, self.silence_ms = [], 0, 0
        return done, self.talking_ms >= BARGE_IN_MS


def wav(pcm: bytes, rate: int = RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return out.getvalue()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None


def broker(grant: dict, path: str, body: bytes, content_type: str, timeout: float = 30) -> tuple[int, bytes]:
    request = urllib.request.Request(grant["url"].rstrip("/") + path, data=body, method="POST",
                                     headers={"Authorization": f"Bearer {grant['grant']}", "Content-Type": content_type, "User-Agent": "vector-desk"})
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(8 * 1024 * 1024)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, b""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def stt(grant: dict, pcm: bytes) -> str:
    status, raw = broker(grant, "/v1/media/stt", wav(pcm), "audio/wav")
    if status != 200:
        return ""
    try:
        return str(json.loads(raw).get("text") or "").strip()
    except ValueError:
        return ""


def tts(grant: dict, text: str, voice: str) -> bytes:
    status, raw = broker(grant, "/v1/media/tts", json.dumps({"text": text[:1000], "voice": voice}).encode("utf-8"), "application/json", timeout=60)
    return raw if status == 200 and raw[:4] == b"RIFF" else b""


ADDRESSED = re.compile(r"\bvector\b|\bvektor\b|\bvictor\b", re.I)


class Voice:
    """Hears the call and speaks for VECTOR. `on_heard(text, addressed, at)`
    gets each utterance's text; `mute(on)` mutes or unmutes VECTOR in Meet.
    Measures what the report needs: end of speech to first sound."""

    def __init__(self, grant: dict, voice: str, env: dict, on_heard, mute, ack: str = "On it."):
        self.grant, self.voice, self.env, self.on_heard, self.mute = grant, voice, env, on_heard, mute
        self.segmenter = Segmenter()
        self.playing: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.ack_wav = b""
        self.ack_text = ack
        self.timings: list = []        # (seconds from the end of the question to the first sound, what)
        self.heard_at = 0.0

    def start(self) -> None:
        self.ack_wav = tts(self.grant, self.ack_text, self.voice)
        threading.Thread(target=self._hear, daemon=True).start()

    def _hear(self) -> None:
        reader = subprocess.Popen(["parec", "-d", f"{SINK}.monitor", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=30"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env)
        size = RATE * 2 * FRAME_MS // 1000
        try:
            while not self.stop.is_set():
                frame = reader.stdout.read(size)
                if not frame:
                    break
                utterance, talking = self.segmenter.feed(frame)
                if talking and self.playing is not None:
                    self.interrupt()
                if utterance:
                    ended = time.time()
                    threading.Thread(target=self._read, args=(utterance, ended), daemon=True).start()
        finally:
            reader.terminate()

    def _read(self, pcm: bytes, ended: float) -> None:
        text = stt(self.grant, pcm)
        if not text:
            return
        addressed = bool(ADDRESSED.search(text))
        if addressed:
            self.heard_at = ended
            if self.ack_wav:
                self.play(self.ack_wav, "acknowledgement")
        self.on_heard(text, addressed, ended)

    def speak(self, text: str) -> dict:
        audio = tts(self.grant, text, self.voice)
        if not audio:
            return {"ok": False, "error": "the lab's voice did not answer"}
        return self.play(audio, "answer")

    def play(self, audio: bytes, what: str) -> dict:
        with self.lock:
            self.interrupt_locked()
            path = os.path.join(self.env.get("HOME", "/tmp"), f"voice-{what}.wav")
            with open(path, "wb") as handle:
                handle.write(audio)
            self.mute(False)
            self.playing = subprocess.Popen(["paplay", "-d", VOICE_SINK, path], env=self.env, stderr=subprocess.DEVNULL)
            if self.heard_at:
                self.timings.append((round(time.time() - self.heard_at, 3), what))
                if what == "answer":
                    self.heard_at = 0.0
            proc = self.playing
        threading.Thread(target=self._finish, args=(proc,), daemon=True).start()
        return {"ok": True}

    def _finish(self, proc: subprocess.Popen) -> None:
        proc.wait()
        with self.lock:
            if self.playing is proc:
                self.playing = None
                self.mute(True)

    def interrupt(self) -> None:
        with self.lock:
            self.interrupt_locked()

    def interrupt_locked(self) -> None:
        """Someone talks over VECTOR: stop at once and mute."""
        if self.playing is not None and self.playing.poll() is None:
            self.playing.terminate()
        self.playing = None
        self.mute(True)
