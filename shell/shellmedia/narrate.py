"""Speaking a script: one clip per line, checked by ear, joined into one track.

Each line is spoken on its own, so its start and end in the track are known
exactly (the captions are timed from them). Then Whisper listens to the
clip: when what it hears is too far from the line (a slurred word, a
skipped phrase), the line is spoken again, at most `retries` times, and the
best take is kept with its score. The scores are in narration.json.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import asdict, dataclass

from . import MediaError, audio
from .script import Line
from .voice import Voice

RATE = 24000
MIN_SCORE = 0.8


@dataclass
class Spoken:
    index: int
    text: str
    chapter: str
    start: float
    end: float
    score: float | None
    heard: str
    takes: int


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower().replace("’", "'"))


def similarity(said: str, heard: str) -> float:
    """How close the transcript is to the line, word by word, 0 to 1."""
    a, b = _words(said), _words(heard)
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def narrate(lines: list[Line], voice: Voice, voice_name: str, out_dir: str, *, gap: float = 0.35, verify: bool = True,
            retries: int = 2, min_score: float = MIN_SCORE, log=print) -> dict:
    """Writes out_dir/narration.wav and out_dir/narration.json; returns the latter."""
    os.makedirs(out_dir, exist_ok=True)
    clips, takes = [], []
    for index, line in enumerate(lines):
        best = None
        for attempt in range(1 + (retries if verify else 0)):
            wav = voice.synthesize(line.text, voice_name)
            pcm = audio.trim(audio.from_wav(wav))
            if pcm.seconds < 0.15:
                continue
            score, heard = None, ""
            if verify:
                heard = voice.transcribe(audio.to_wav(pcm))
                score = similarity(line.text, heard)
            if best is None or (score or 0) > (best[1] or 0):
                best = (pcm, score, heard, attempt + 1)
            if not verify or (score is not None and score >= min_score):
                break
        if best is None:
            raise MediaError(f"the voice gave no audio for line {index + 1}")
        pcm, score, heard, count = best
        with open(os.path.join(out_dir, f"line-{index + 1:03d}.wav"), "wb") as handle:
            handle.write(audio.to_wav(pcm))
        clips.append(pcm)
        takes.append((score, heard, count))
        if verify and score is not None and score < min_score:
            log(f"line {index + 1}: Whisper heard {score:.0%} of it after {count} takes; kept the best take")
    track, spans = audio.join(clips, gap, RATE)
    with open(os.path.join(out_dir, "narration.wav"), "wb") as handle:
        handle.write(audio.to_wav(track))
    spoken = [Spoken(i, line.text, line.chapter, round(s, 3), round(e, 3), None if t[0] is None else round(t[0], 3), t[1], t[2])
              for i, (line, (s, e), t) in enumerate(zip(lines, spans, takes))]
    scores = [s.score for s in spoken if s.score is not None]
    result = {
        "schema": 1,
        "voice": voice_name,
        "backend": voice.name,
        "seconds": round(track.seconds, 3),
        "verified": bool(verify),
        "min_score": round(min(scores), 3) if scores else None,
        "lines": [asdict(s) for s in spoken],
    }
    with open(os.path.join(out_dir, "narration.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    return result


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("lines"), list):
        raise MediaError(f"{path} is not a narration.json")
    return data
