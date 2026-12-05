"""The narration script: short spoken lines, grouped in chapters.

From a brief (plain text or Markdown: a line `# Title` starts a chapter,
paragraphs become sentences), from a run's receipt (receipt.json: what was
delivered, why, how to check it), or from a single text. Markdown is taken
out: what is read aloud is what a person would say.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from . import MediaError

MAX_LINE_CHARS = 220
MAX_LINES = 60
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_CODE = re.compile(r"`([^`]*)`")
_EMPHASIS = re.compile(r"(\*\*|__|\*|_)(\S(?:.*?\S)?)\1")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_URL = re.compile(r"https?://\S+")


@dataclass
class Line:
    text: str
    chapter: str = ""


def spoken(text: str) -> str:
    """Markdown and addresses out; what remains, on one line."""
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    text = _CODE.sub(r"\1", text)
    text = _EMPHASIS.sub(r"\2", text)
    text = text.replace("->", " to ").replace("&", " and ")
    return " ".join(text.split())


def _split_long(sentence: str) -> list[str]:
    if len(sentence) <= MAX_LINE_CHARS:
        return [sentence]
    parts, current = [], ""
    for piece in re.split(r"(?<=[,;:])\s+", sentence):
        if current and len(current) + 1 + len(piece) > MAX_LINE_CHARS:
            parts.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        parts.append(current)
    out = []
    for part in parts:
        while len(part) > MAX_LINE_CHARS:
            cut = part.rfind(" ", 0, MAX_LINE_CHARS)
            cut = cut if cut > 0 else MAX_LINE_CHARS
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            out.append(part)
    return out


def sentences(paragraph: str) -> list[str]:
    text = spoken(paragraph)
    if not text:
        return []
    out = []
    for sentence in _SENTENCE.split(text):
        sentence = sentence.strip()
        if sentence:
            if sentence[-1] not in ".!?":
                sentence += "."
            out.extend(_split_long(sentence))
    return out


def from_brief(text: str) -> list[Line]:
    lines: list[Line] = []
    chapter = ""
    paragraph: list[str] = []

    def flush():
        for sentence in sentences(" ".join(paragraph)):
            lines.append(Line(sentence, chapter))
        paragraph.clear()

    for raw in text.splitlines():
        stripped = raw.strip()
        heading = re.match(r"^#{1,3}\s+(.*)$", stripped)
        if heading:
            flush()
            chapter = spoken(heading.group(1)).rstrip(".:") or chapter
            continue
        if not stripped:
            flush()
            continue
        if _BULLET.match(raw):
            flush()
            paragraph.append(_BULLET.sub("", raw))
            flush()
            continue
        paragraph.append(stripped)
    flush()
    return _checked(lines)


def from_receipt(receipt: dict) -> list[Line]:
    """From an agent run's receipt.json (scripts/agentlib/receipt.py's keys)."""
    if not isinstance(receipt, dict):
        raise MediaError("the receipt is not a JSON object")
    lines: list[Line] = []
    for key, chapter, most in (("delivered", "What changed", 4), ("why", "Why", 3), ("check_it_yourself", "Check it yourself", 2)):
        value = receipt.get(key)
        if isinstance(value, str):
            for sentence in sentences(value)[:most]:
                lines.append(Line(sentence, chapter))
    decisions = receipt.get("decisions")
    if isinstance(decisions, list):
        for item in decisions[:2]:
            if isinstance(item, dict) and isinstance(item.get("what"), str):
                for sentence in sentences("Decision: " + item["what"])[:1]:
                    lines.append(Line(sentence, "Decisions"))
    return _checked(lines)


def from_text(text: str) -> list[Line]:
    return _checked([Line(s) for s in sentences(text)])


def _checked(lines: list[Line]) -> list[Line]:
    if not lines:
        raise MediaError("the script came out empty: nothing to say")
    if len(lines) > MAX_LINES:
        raise MediaError(f"the script has {len(lines)} lines; at most {MAX_LINES} (a demo is short)")
    return lines


def save(lines: list[Line], path: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "lines": [asdict(line) for line in lines]}, handle, indent=1)


def load(path: str) -> list[Line]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    return _checked([Line(str(item["text"]), str(item.get("chapter", ""))) for item in data["lines"]])


def as_text(lines: list[Line]) -> str:
    out, chapter = [], None
    for line in lines:
        if line.chapter != chapter:
            chapter = line.chapter
            if chapter:
                out.append(f"\n# {chapter}")
        out.append(line.text)
    return "\n".join(out).strip() + "\n"
