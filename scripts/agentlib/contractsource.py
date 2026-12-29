"""Lossless contract source carried by trusted jobs and ledger records.

The source checksum detects damaged handoffs; callers still authenticate the
archive or ledger author and task. Display text is never decoded into code.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json

from . import contract

# The longest contract, and the most bytes it may have as it is stored. A contract is kept in one ledger comment, as its display text and
# again in base64, and GitHub takes 65,536 characters of a comment: MAX_BYTES of text and a third more of it fit. The design judge reads
# as many characters (visionjudge.MAX_ACCEPTANCE). It was 4,000 until 2026-12-27, for no such reason: six finished runs a day were lost to it.
MAX_CHARS = 12000
MAX_BYTES = 26000
_PREFIX = "\n\n<!-- agent-contract-source "
_SUFFIX = " -->"


class SourceError(ValueError):
    pass


def too_long(text: str) -> bool:
    return len(text) > MAX_CHARS or len(json.dumps(text, ensure_ascii=False).encode("utf-8", "replace")) > MAX_BYTES


def checked(text: str) -> str:
    if not isinstance(text, str) or too_long(text):
        raise SourceError(f"acceptance source must be text of at most {MAX_CHARS} characters; it cannot be truncated for execution")
    return text


def envelope(text: str) -> dict:
    raw = checked(text).encode("utf-8")
    return {"version": 1, "sha256": hashlib.sha256(raw).hexdigest(), "source": text}


def legacy(text: str) -> str:
    if any(row["check"] for row in contract.parse(text)["rows"]):
        raise SourceError("the stored acceptance contract has executable checks but only presentation text; recover its raw acceptance.md from a hash-verified archive before retrying")
    return text


def unpack(value: object) -> str:
    if not isinstance(value, dict) or set(value) != {"version", "sha256", "source"} or type(value["version"]) is not int or value["version"] != 1:
        raise SourceError("the acceptance source handoff has an unsupported shape or version")
    text = checked(value["source"])
    if envelope(text)["sha256"] != value["sha256"]:
        raise SourceError("the acceptance source checksum does not match")
    return text


def stored(display: str, source: str) -> str:
    data = json.dumps(envelope(source), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return display + _PREFIX + base64.b64encode(data).decode("ascii") + _SUFFIX


def split(body: str) -> tuple[str, str | None]:
    display, sep, payload = body.partition(_PREFIX)
    return display, payload if sep else None


def executable(body: str) -> str:
    display, payload = split(body)
    if payload is None:
        return legacy(display)
    if not payload.endswith(_SUFFIX) or len(payload) > 40000:
        raise SourceError("the stored acceptance source is incomplete or oversized")
    try:
        value = json.loads(base64.b64decode(payload[:-len(_SUFFIX)], validate=True))
    except (ValueError, binascii.Error) as error:
        raise SourceError("the stored acceptance source is not a valid envelope") from error
    return unpack(value)
