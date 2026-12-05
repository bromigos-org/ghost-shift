"""Captions and chapters from a narration.

Every line of the script was spoken as its own clip, so where it starts and
ends in the track is known to the millisecond (narration.json). A line is
cut into cues of at most two lines of 42 characters (the usual limit for
reading speed), and a line's time is shared among its cues by their length.
Whisper's check of each line (its score in narration.json) is carried into
captions.json, so a reader can see which lines it heard differently.
"""

from __future__ import annotations

import json
import os

MAX_CHARS = 42
MAX_LINES = 2


def _wrap(words: list[str], width: int) -> list[str]:
    rows, row = [], ""
    for word in words:
        if row and len(row) + 1 + len(word) > width:
            rows.append(row)
            row = word
        else:
            row = f"{row} {word}".strip()
    if row:
        rows.append(row)
    if len(rows) == 2:
        # Two rows of about equal length read better than a long one and a stub.
        splits = [(max(len(" ".join(words[:i])), len(" ".join(words[i:]))), i) for i in range(1, len(words))]
        fitting = [(longest, i) for longest, i in splits if longest <= width]
        if fitting:
            _, i = min(fitting)
            rows = [" ".join(words[:i]), " ".join(words[i:])]
    return rows


def _groups(words: list[str], max_chars: int, max_lines: int) -> list[list[str]]:
    """The words in as few cues as fit, of about equal length, so that no
    cue is a lone word left over."""
    text = " ".join(words)
    count = max(1, -(-len(text) // (max_chars * max_lines)))
    while True:
        target = len(text) / count
        chunks, current = [], []
        for word in words:
            if current and len(" ".join(current + [word])) > target * 1.08 and len(chunks) < count - 1:
                chunks.append(current)
                current = []
            current.append(word)
        chunks.append(current)
        wrapped = [_wrap(chunk, max_chars) for chunk in chunks]
        if all(len(rows) <= max_lines for rows in wrapped) or count >= len(words):
            return wrapped
        count += 1


def cues(narration: dict, max_chars: int = MAX_CHARS, max_lines: int = MAX_LINES) -> list[dict]:
    out = []
    for line in narration["lines"]:
        groups = _groups(line["text"].split(), max_chars, max_lines)
        total = sum(len(" ".join(g)) for g in groups) or 1
        start, span = float(line["start"]), float(line["end"]) - float(line["start"])
        for group in groups:
            share = span * len(" ".join(group)) / total
            out.append({"start": round(start, 3), "end": round(start + share, 3), "text": "\n".join(group), "line": line["index"],
                        "score": line.get("score")})
            start += share
    return out


def _stamp(seconds: float, sep: str) -> str:
    millis = int(round(seconds * 1000))
    hours, millis = divmod(millis, 3600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{millis:03d}"


def srt(items: list[dict]) -> str:
    return "\n".join(f"{n}\n{_stamp(c['start'], ',')} --> {_stamp(c['end'], ',')}\n{c['text']}\n" for n, c in enumerate(items, 1))


def vtt(items: list[dict]) -> str:
    return "WEBVTT\n\n" + "\n".join(f"{_stamp(c['start'], '.')} --> {_stamp(c['end'], '.')}\n{c['text']}\n" for c in items)


def chapters(narration: dict) -> list[dict]:
    """[{start, title}], the first at 0:00 (YouTube's rule)."""
    out: list[dict] = []
    for line in narration["lines"]:
        title = line.get("chapter") or ""
        if title and (not out or out[-1]["title"] != title):
            out.append({"start": float(line["start"]), "title": title})
    if not out:
        return []
    out[0]["start"] = 0.0
    return out


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def chapters_text(items: list[dict]) -> str:
    """For a video description: one `0:00 Title` per chapter. YouTube shows
    them when there are at least three, each 10 seconds or longer."""
    return "".join(f"{_clock(c['start'])} {c['title']}\n" for c in items)


def ffmetadata(items: list[dict], total: float) -> str:
    """Chapters for ffmpeg to embed in an MP4."""
    out = [";FFMETADATA1"]
    for index, chapter in enumerate(items):
        end = items[index + 1]["start"] if index + 1 < len(items) else total
        title = chapter["title"].replace("\\", "\\\\").replace("=", "\\=").replace(";", "\\;").replace("#", "\\#").replace("\n", " ")
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(chapter['start'] * 1000)}", f"END={int(end * 1000)}", f"title={title}"]
    return "\n".join(out) + "\n"


def write(narration: dict, out_dir: str) -> dict:
    """captions.srt, captions.vtt, captions.json and chapters.txt in out_dir."""
    os.makedirs(out_dir, exist_ok=True)
    items = cues(narration)
    marks = chapters(narration)
    paths = {
        "srt": os.path.join(out_dir, "captions.srt"),
        "vtt": os.path.join(out_dir, "captions.vtt"),
        "json": os.path.join(out_dir, "captions.json"),
        "chapters": os.path.join(out_dir, "chapters.txt"),
    }
    with open(paths["srt"], "w", encoding="utf-8") as handle:
        handle.write(srt(items))
    with open(paths["vtt"], "w", encoding="utf-8") as handle:
        handle.write(vtt(items))
    with open(paths["json"], "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "cues": items, "chapters": marks, "min_score": narration.get("min_score")}, handle, indent=1)
    with open(paths["chapters"], "w", encoding="utf-8") as handle:
        handle.write(chapters_text(marks))
    return paths
