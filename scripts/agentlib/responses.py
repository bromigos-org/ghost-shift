"""Reading an answer of the Responses API, streamed (server-sent events).

Shared by two readers that ask a frontier model through the model gateway
and must not take a broken answer for a finished one: the gate reviewer
(scripts/review.py) and the lead (lead/lead.py, which copies this file into
its image beside itself; nothing else of this library goes there). So: the
standard library only, and no import of anything else in agentlib.

    sse_events(response, deadline, max_bytes, clock)  the events of a stream
    completed_response(events)                        its one finished response
    response_text(response)                           that response's one text
    usage_of(response)                                its token counts, or {}
    model_unavailable(error)                          an HTTP 400/404 that says
                                                      the model cannot be served

Every failure is NoAnswer (BrokeOff when the connection broke), whose
message is fixed words of ours, never text from a model or the gateway.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error

__all__ = ["NoAnswer", "BrokeOff", "EVENTS", "MAX_STREAM_BYTES", "ERROR_BODY_BYTES", "MODEL_UNAVAILABLE", "sse_events", "completed_response",
           "response_text", "usage_of", "model_unavailable"]

# One stream may hold this much (the text arrives twice, piece by piece and
# whole).
MAX_STREAM_BYTES = 8 * 1024 * 1024
# How much of an HTTP error's body is read to tell whether it is about the
# model.
ERROR_BODY_BYTES = 4096
# The events of the stream that decide anything. Every other named event
# (the pieces of text as they are written, progress) is passed over unread.
EVENTS = ("response.completed", "response.failed", "response.incomplete", "error")
# What the gateway, or the provider behind it, writes in an HTTP 400 or 404
# when it cannot serve a model at all: unknown, not supported for this
# account, not allowed for this key. Only that sends the question on to a
# fallback model; any other 400 is the asker's own mistake.
MODEL_UNAVAILABLE = re.compile(
    r"model_not_found|model_not_supported|invalid model name|unknown model|unsupported model|no such model|not allowed to access model"
    r"|\bmodel\b[^{}\n]{0,80}?(?:\bnot supported|\bdoes not exist|\bnot found|\bnot available|\bnot allowed)",
    re.I,
)


class NoAnswer(Exception):
    """The gateway began to answer and what came is not one finished answer.
    The message is the note: fixed words of ours, never text from a model or
    from the gateway."""


class BrokeOff(NoAnswer):
    """The connection broke while the stream was read."""


def sse_events(response, deadline: float, max_bytes: int = MAX_STREAM_BYTES, clock=time.monotonic):
    """The events of a server-sent event stream, as (event name, data bytes),
    read a piece at a time. Stops with NoAnswer when the stream is larger
    than `max_bytes`, when `deadline` (on `clock`) has passed, or when the
    connection breaks. The time is looked at after every piece read; a
    connection that says nothing at all is cut by the socket's own time
    limit, set when it was opened.

    Where the stream ends, what is left counts as its last line and its last
    event. A stream cut in the middle of an event is caught by the reader of
    that event: half a line of JSON does not parse."""
    total, rest, name, data = 0, b"", "", []
    while True:
        try:
            piece = response.read1(64 * 1024)
        except TimeoutError:
            raise NoAnswer("the answer took too long") from None
        except (OSError, http.client.HTTPException):
            raise BrokeOff("the stream broke off before it ended") from None
        if clock() > deadline:
            raise NoAnswer("the answer took too long")
        total += len(piece)
        if total > max_bytes:
            raise NoAnswer(f"the stream was larger than {max_bytes} bytes")
        if piece:
            *lines, rest = (rest + piece).split(b"\n")
        else:
            lines, rest = [rest, b""], b""
        for line in lines:
            line = line.rstrip(b"\r")
            if not line:
                # An empty line ends an event.
                if data:
                    yield name, b"\n".join(data)
                name, data = "", []
            elif not line.startswith(b":"):  # a line that starts with a colon is a comment (a keep-alive)
                field, _, value = line.partition(b":")
                value = value[1:] if value.startswith(b" ") else value
                if field == b"event":
                    name = value.decode("utf-8", "replace")
                elif field == b"data":
                    data.append(value)
        if not piece:
            return


def completed_response(events) -> dict:
    """The `response` object of the stream's one `response.completed` event.

    The stream must hold exactly one such event, with nothing after it but
    the `[DONE]` line or the end of the stream (without `[DONE]`: a
    connection that ended, not one that broke). A `response.failed`, a
    `response.incomplete` or an `error` event anywhere, an event that decides
    something and cannot be read, or a stream that stops before the finished
    answer is NoAnswer. The text is never put together from the pieces the
    stream sends while the model writes."""
    completed, ended = None, False
    try:
        for name, data in events:
            if ended:
                raise NoAnswer("the stream went on after it had ended")
            if data == b"[DONE]":
                ended = True
                continue
            if completed is not None:
                # A second `response.completed` included.
                raise NoAnswer("the stream went on after the finished answer")
            if name and name not in EVENTS:
                continue
            try:
                event = json.loads(data)
            except (ValueError, RecursionError):
                event = None
            if not isinstance(event, dict):
                raise NoAnswer("the stream held an event that could not be read")
            kind = event.get("type") if isinstance(event.get("type"), str) else ""
            kinds = {name, kind} - {""}
            if "error" in kinds or event.get("error") is not None:
                raise NoAnswer("the gateway reported an error in the stream")
            if "response.failed" in kinds:
                raise NoAnswer("the model's answer failed")
            if "response.incomplete" in kinds:
                raise NoAnswer("the answer was cut off")
            if kinds == {"response.completed"}:
                completed = event.get("response")
                if not isinstance(completed, dict):
                    raise NoAnswer("the finished answer was not a response object")
            elif not kinds or "response.completed" in kinds:
                # No kind at all, or a name and a type that disagree.
                raise NoAnswer("the stream held an event that could not be read")
    except BrokeOff:
        # The connection broke instead of ending. After the `[DONE]` line
        # that takes nothing away: the stream had said that it was over.
        if not ended:
            raise
    if completed is None:
        raise NoAnswer("the stream ended without a finished answer")
    return completed


def response_text(response: dict) -> str:
    """The one piece of text of a finished response object."""
    if response.get("status") != "completed":
        # Cut off, filtered or failed: whatever is in there is not a finished
        # answer and must not be read as one.
        raise NoAnswer("the answer did not finish normally (its status is not `completed`)")
    output = response.get("output")
    if not isinstance(output, list):
        raise NoAnswer("the gateway's answer was not one piece of text")
    parts = [
        part.get("text") for item in output if isinstance(item, dict) and item.get("type") == "message" and isinstance(item.get("content"), list)
        for part in item["content"] if isinstance(part, dict) and part.get("type") == "output_text"
    ]
    if len(parts) != 1 or not isinstance(parts[0], str):
        raise NoAnswer("the gateway's answer was not one piece of text")
    return parts[0]


def usage_of(response: dict) -> dict:
    """The token counts of a finished response object, as the gateway gave
    them: {input, output, cached, reasoning}, each only when it is a plain
    whole number (cached and reasoning are parts of input and output). {} when
    the response has no usage. Read for measuring only: nothing
    decides from it."""
    usage = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(usage, dict):
        return {}
    found = {"input": usage.get("input_tokens"), "output": usage.get("output_tokens"),
             "cached": (usage.get("input_tokens_details") or {}).get("cached_tokens") if isinstance(usage.get("input_tokens_details"), dict) else None,
             "reasoning": (usage.get("output_tokens_details") or {}).get("reasoning_tokens") if isinstance(usage.get("output_tokens_details"), dict) else None}
    return {k: v for k, v in found.items() if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10 ** 10}


def model_unavailable(error: urllib.error.HTTPError, max_bytes: int = ERROR_BODY_BYTES) -> bool:
    """Does this HTTP 400 or 404 say that the gateway cannot serve the model
    at all? Read from the start of the error's body, which is looked at for
    this and never repeated anywhere."""
    try:
        return error.code in (400, 404) and bool(MODEL_UNAVAILABLE.search(error.read(max_bytes).decode("utf-8", "replace")))
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
