"""Mono 16-bit PCM WAV, with the standard library: read, write, trim the
silence at the ends, join with gaps. The voice service speaks 24 kHz mono."""

from __future__ import annotations

import array
import io
import math
import sys
import wave
from dataclasses import dataclass

from . import MediaError


@dataclass
class Pcm:
    rate: int
    samples: array.array  # signed 16-bit, mono

    @property
    def seconds(self) -> float:
        return len(self.samples) / self.rate if self.rate else 0.0


def _native(samples: array.array) -> array.array:
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def from_wav(data: bytes) -> Pcm:
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            channels, width, rate = handle.getnchannels(), handle.getsampwidth(), handle.getframerate()
            frames = handle.readframes(handle.getnframes())
    except (wave.Error, EOFError) as error:
        raise MediaError(f"not a WAV file: {error}") from None
    if width != 2:
        raise MediaError(f"WAV with {8 * width}-bit samples; 16-bit expected")
    samples = _native(array.array("h", frames[: len(frames) // 2 * 2]))
    if channels > 1:
        samples = array.array("h", (sum(samples[i:i + channels]) // channels for i in range(0, len(samples), channels)))
    return Pcm(rate, samples)


def from_pcm(raw: bytes, rate: int) -> Pcm:
    return Pcm(rate, _native(array.array("h", raw[: len(raw) // 2 * 2])))


def to_wav(pcm: Pcm) -> bytes:
    out = io.BytesIO()
    samples = array.array("h", pcm.samples)
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(pcm.rate)
        handle.writeframes(samples.tobytes())
    return out.getvalue()


def silence(seconds: float, rate: int) -> Pcm:
    return Pcm(rate, array.array("h", bytes(2 * max(0, int(round(seconds * rate))))))


def trim(pcm: Pcm, threshold: float = 0.012, pad: float = 0.06, window: float = 0.02) -> Pcm:
    """Without the quiet at both ends, keeping `pad` seconds of it. A clip
    that is quiet throughout is returned as it is."""
    size = max(1, int(window * pcm.rate))
    limit = threshold * 32768
    loud = []
    for start in range(0, len(pcm.samples), size):
        chunk = pcm.samples[start:start + size]
        rms = math.sqrt(sum(s * s for s in chunk) / len(chunk)) if chunk else 0.0
        loud.append(rms >= limit)
    if not any(loud):
        return pcm
    first = loud.index(True)
    last = len(loud) - 1 - loud[::-1].index(True)
    keep = int(pad * pcm.rate)
    begin = max(0, first * size - keep)
    end = min(len(pcm.samples), (last + 1) * size + keep)
    return Pcm(pcm.rate, pcm.samples[begin:end])


def resample(pcm: Pcm, rate: int) -> Pcm:
    """Linear resampling; enough to join clips of different rates."""
    if pcm.rate == rate or not pcm.samples:
        return Pcm(rate, array.array("h", pcm.samples))
    ratio = pcm.rate / rate
    count = int(len(pcm.samples) / ratio)
    src = pcm.samples
    out = array.array("h", bytes(2 * count))
    last = len(src) - 1
    for i in range(count):
        pos = i * ratio
        j = int(pos)
        frac = pos - j
        a = src[j]
        b = src[j + 1] if j < last else a
        out[i] = int(a + (b - a) * frac)
    return Pcm(rate, out)


def join(clips: list[Pcm], gap: float, rate: int, lead: float = 0.25, tail: float = 0.4) -> tuple[Pcm, list[tuple[float, float]]]:
    """The clips one after another with `gap` seconds between them, after
    `lead` seconds of quiet and before `tail`. Returns the audio and each
    clip's (start, end) in seconds."""
    out = array.array("h")
    spans = []
    out.extend(silence(lead, rate).samples)
    for index, clip in enumerate(clips):
        clip = resample(clip, rate)
        start = len(out) / rate
        out.extend(clip.samples)
        spans.append((start, len(out) / rate))
        if index < len(clips) - 1:
            out.extend(silence(gap, rate).samples)
    out.extend(silence(tail, rate).samples)
    return Pcm(rate, out), spans
