"""Speech: text to speech and speech to text, behind one interface.

Three backends:

  broker  The way a ghost speaks. The lab voice (Qwen3-TTS and Whisper on the
          lab's GPU), reached through the account broker's media port with
          this run's media grant (grant.py). The shell holds no credential
          and cannot reach the voice service itself; the broker speaks only
          the voices its configuration names (VECTOR's, the ghosts'
          assigned ones) and never takes reference audio, so no one's
          likeness can be cloned from a shell.
  direct  The voice service's own API at SHELL_MEDIA_VOICE_URL, for use
          inside the lab by the operator's own tools (no grant). Voices by
          name from the same kind of list (SHELL_MEDIA_VOICES, JSON name ->
          voice id); it never uploads a reference either.
  mock    No service: tones in the rhythm of speech, and a transcript that
          is exactly the text. For tests and CI, where the lab is out of
          reach.

Voices are names (`vector`, a ghost's name), never audio.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import ssl
from array import array

from . import MediaError, audio, http
from .grant import Grant

VOICE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
MAX_TEXT_CHARS = 1000
# VECTOR's voice and the voice service's own designed default: both are
# designed voices (made from a text description), no one's recording.
# The ids are the voice service's (the first hex of the reference's sha256).
DEFAULT_VOICES = {"vector": "bf3fe4beef178e35", "default": "default"}


class Voice:
    name = "voice"

    def voices(self) -> list[str]:
        raise NotImplementedError

    def synthesize(self, text: str, voice: str) -> bytes:
        """WAV bytes of `text` spoken in `voice`."""
        raise NotImplementedError

    def transcribe(self, wav: bytes) -> str:
        raise NotImplementedError


def _check(text: str, voice: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise MediaError("nothing to say")
    if len(text) > MAX_TEXT_CHARS:
        raise MediaError(f"a line longer than {MAX_TEXT_CHARS} characters; split it")
    if not VOICE_RE.fullmatch(voice):
        raise MediaError(f"{voice!r} is not a voice name")
    return text


class BrokerVoice(Voice):
    name = "broker"

    def __init__(self, grant: Grant, request=http.request):
        self.grant = grant
        self._request = request

    def _call(self, method: str, path: str, body: bytes | None = None, content_type: str = "", timeout: float = 300) -> tuple[int, dict, bytes]:
        if self.grant.expired:
            raise MediaError("this run's media grant has expired")
        headers = {"Authorization": f"Bearer {self.grant.value}", "User-Agent": "shell-media"}
        if content_type:
            headers["Content-Type"] = content_type
        return self._request(self.grant.url + path, method, body, headers, timeout)

    @staticmethod
    def _refusal(status: int, raw: bytes) -> str:
        try:
            why = json.loads(raw.decode("utf-8")).get("error", "")
        except (ValueError, AttributeError):
            why = ""
        return f"{status} {why}".strip()

    def grant_info(self) -> dict:
        status, _, raw = self._call("GET", "/v1/media/grant", timeout=30)
        if status != 200:
            raise MediaError(f"the media service refused this run's grant ({self._refusal(status, raw)})")
        return json.loads(raw.decode("utf-8"))

    def voices(self) -> list[str]:
        return list(self.grant_info().get("voices", []))

    def synthesize(self, text: str, voice: str) -> bytes:
        text = _check(text, voice)
        status, head, raw = self._call("POST", "/v1/media/tts", json.dumps({"text": text, "voice": voice}).encode(), "application/json")
        if status != 200 or not head.get("content-type", "").startswith("audio/wav"):
            raise MediaError(f"the lab voice did not speak ({self._refusal(status, raw)})")
        return raw

    def transcribe(self, wav: bytes) -> str:
        status, _, raw = self._call("POST", "/v1/media/stt", wav, "audio/wav")
        if status != 200:
            raise MediaError(f"the lab's Whisper did not answer ({self._refusal(status, raw)})")
        text = json.loads(raw.decode("utf-8")).get("text", "")
        return text if isinstance(text, str) else ""


class DirectVoice(Voice):
    """The voice service's own API (helm/voice in the infrastructure repo):
    POST /v1/tts/stream -> raw s16le PCM with X-Sample-Rate; POST /v1/stt."""
    name = "direct"

    def __init__(self, url: str, voices: dict | None = None, cafile: str | None = None, request=http.request):
        self.url = url.rstrip("/")
        self.registry = dict(voices or DEFAULT_VOICES)
        self.context = ssl.create_default_context(cafile=cafile) if cafile else None
        self._request = request

    def voices(self) -> list[str]:
        return sorted(self.registry)

    def synthesize(self, text: str, voice: str) -> bytes:
        text = _check(text, voice)
        if voice not in self.registry:
            raise MediaError(f"no voice called {voice!r} here (known: {', '.join(self.voices())})")
        body = json.dumps({"text": text, "voice": self.registry[voice], "language": "English"}).encode()
        status, head, raw = self._request(self.url + "/v1/tts/stream", "POST", body, {"Content-Type": "application/json"}, 300,
                                          context=self.context)
        if status != 200:
            raise MediaError(f"the voice service answered {status}: {raw[:200].decode('utf-8', 'replace')}")
        rate = int(head.get("x-sample-rate", "24000"))
        return audio.to_wav(audio.from_pcm(raw, rate))

    def transcribe(self, wav: bytes) -> str:
        status, _, raw = self._request(self.url + "/v1/stt?language=en", "POST", wav, {"Content-Type": "audio/wav"}, 300, context=self.context)
        if status != 200:
            raise MediaError(f"the voice service's speech to text answered {status}")
        text = json.loads(raw.decode("utf-8")).get("text", "")
        return text if isinstance(text, str) else ""


class MockVoice(Voice):
    """Tones, about one per word, in the rhythm of speech; transcribes its own
    clips back to exactly the text it was given."""
    name = "mock"
    RATE = 24000

    def __init__(self, seconds_per_word: float = 0.3):
        self.per_word = seconds_per_word
        self._said: dict = {}

    def voices(self) -> list[str]:
        return sorted(DEFAULT_VOICES)

    def synthesize(self, text: str, voice: str) -> bytes:
        text = _check(text, voice)
        base = 160 + (int(hashlib.sha256(voice.encode()).hexdigest()[:2], 16) % 80)
        samples = array("h")
        for index, word in enumerate(text.split()):
            length = int(self.RATE * self.per_word * (0.6 + min(len(word), 10) / 12))
            pitch = base * (1 + 0.08 * (index % 3))
            for n in range(length):
                envelope = math.sin(math.pi * n / length)
                samples.append(int(9000 * envelope * math.sin(2 * math.pi * pitch * n / self.RATE)))
            samples.extend(array("h", bytes(2 * int(self.RATE * 0.06))))
        wav = audio.to_wav(audio.Pcm(self.RATE, samples))
        self._said[self._key(wav)] = text
        return wav

    @staticmethod
    def _key(wav: bytes) -> str:
        """The clip's first sounds: the same after its quiet ends are trimmed."""
        samples = audio.from_wav(wav).samples
        start = next((i for i, s in enumerate(samples) if s), 0)
        return hashlib.sha256(samples[start:start + 2000].tobytes()).hexdigest()

    def transcribe(self, wav: bytes) -> str:
        return self._said.get(self._key(wav), "")


def from_environment(backend: str = "", grant: Grant | None = None) -> Voice:
    """The backend `backend` names, or SHELL_MEDIA_VOICE_BACKEND, or the broker
    when this run has a media grant."""
    backend = backend or os.environ.get("SHELL_MEDIA_VOICE_BACKEND", "")
    if not backend:
        backend = "broker" if grant is not None else ""
    if backend == "broker":
        if grant is None:
            raise MediaError("no media grant in this shell (SHELL_MEDIA_GRANT_FILE): the lab voice is reached only with this run's grant")
        return BrokerVoice(grant)
    if backend == "direct":
        url = os.environ.get("SHELL_MEDIA_VOICE_URL", "")
        if not url:
            raise MediaError("the direct voice backend needs SHELL_MEDIA_VOICE_URL")
        voices = DEFAULT_VOICES
        if os.environ.get("SHELL_MEDIA_VOICES"):
            voices = json.loads(os.environ["SHELL_MEDIA_VOICES"])
            if not isinstance(voices, dict) or not all(VOICE_RE.fullmatch(str(k)) and isinstance(v, str) for k, v in voices.items()):
                raise MediaError("SHELL_MEDIA_VOICES is not a JSON object of voice names to voice ids")
        return DirectVoice(url, voices, cafile=os.environ.get("SHELL_MEDIA_CAFILE") or None)
    if backend == "mock":
        return MockVoice()
    raise MediaError("no voice: this shell has no media grant. Set SHELL_MEDIA_VOICE_BACKEND=mock for a silent-voice draft, "
                     "or run where the agent job handed over a grant")
