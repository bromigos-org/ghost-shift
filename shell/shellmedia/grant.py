"""This run's media grant: what lets a ghost's shell use the lab voice and
company storage, for this one run.

A ghost holds no credential of the lab. When the agent job exchanges its
one-time ticket at the account broker, the broker's answer may carry a
media grant as well (docs/media.md): a random value good for a few hours,
for this run only, that opens four routes on the broker's media port and
nothing else. The job writes it to a file (mode 600) and names the file in
SHELL_MEDIA_GRANT_FILE. The grant never appears in a command line, a log
or a manifest.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

from . import MediaError

ENV = "SHELL_MEDIA_GRANT_FILE"
GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")


@dataclass(frozen=True)
class Grant:
    value: str
    url: str
    expires_at: float

    def __repr__(self) -> str:  # never the value
        return f"Grant(url={self.url!r}, expires_at={int(self.expires_at)})"

    @property
    def expired(self) -> bool:
        return time.time() >= self.expires_at


def parse(data: dict) -> Grant:
    value, url, expires = data.get("grant"), data.get("url"), data.get("expires_at")
    if not isinstance(value, str) or not GRANT_RE.fullmatch(value):
        raise MediaError("the media grant file holds no usable grant")
    if not isinstance(url, str) or not URL_RE.fullmatch(url.rstrip("/")):
        raise MediaError("the media grant file names no usable media address")
    if not isinstance(expires, (int, float)) or isinstance(expires, bool):
        raise MediaError("the media grant file has no expiry")
    return Grant(value, url.rstrip("/"), float(expires))


def load(path: str | None = None) -> Grant | None:
    """The grant named by SHELL_MEDIA_GRANT_FILE, or None when there is none."""
    path = path or os.environ.get(ENV, "")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise MediaError(f"the media grant file could not be read: {type(error).__name__}") from None
    if not isinstance(data, dict):
        raise MediaError("the media grant file is not a JSON object")
    return parse(data)
