"""Credential state, for the account broker (docs/shift-doctor.md,
"Credentials").

What the broker knows about each credential it holds for a business, so
that the shift doctor can warn before one runs out and see one that a
service refused:

  * its name and kind (`claude_1`, a setup token; `plane`, an API key;
    `linear`, the workspace's OAuth app or a personal key);
  * `last_ok`: when the broker last used it and was answered (for a Claude
    token: when it last handed it to a job; Anthropic's own answer is never
    seen here);
  * `last_refused`: when a service last refused it (401 or 403, or the
    OAuth token request refused), or the broker could not use it (a Claude
    token's file missing or malformed), with a short reason, and how many
    such refusals in the last 24 hours;
  * `expires_at`, when that is known: from an OAuth answer (`expires_in`),
    or from metadata the operator stored beside the token (below).

Never a value. The book holds names, kinds, times, reasons the broker wrote
itself and HTTP status numbers: nothing read from a token file. The
metadata files are read here and only here, and only a date or a time of a
fixed shape counts; anything else in one is "unknown".

Operator metadata, files beside the token (the lab's secret store fills
them like the token itself, from fields of the same entry):

    <accounts>/<business>/claude_<n>_issued    when the setup token was
                                               made; it lives CLAUDE_TOKEN_DAYS
    <accounts>/<business>/claude_<n>_expires   when it expires (overrides)
    <plane dir>/<business>/plane_token_expires
    <linear dir>/<business>/linear_token_expires
    <linear dir>/<business>/client_secret_expires

each `YYYY-MM-DD` (midnight UTC) or `YYYY-MM-DDTHH:MM:SSZ`.

State is in memory: a restart forgets `last_ok` and `last_refused`, and the
next use writes them again. Standard library only; broker.py and linear.py
import it.
"""

from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timezone

# `claude setup-token` makes a token that lives a year.
CLAUDE_TOKEN_DAYS = 365
REFUSAL_WINDOW_SECONDS = 86400
MAX_REFUSALS_KEPT = 50
MAX_ENTRIES = 2000
MAX_METADATA_BYTES = 64

_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:T([0-9]{2}):([0-9]{2}):([0-9]{2})Z)?")
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")
_REASON_RE = re.compile(r"[a-z0-9_]{1,40}")
_ACCOUNT_FILE_RE = re.compile(r"claude_([1-9][0-9]?)")


def iso(moment: float | None) -> str | None:
    if moment is None:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_moment(text: str) -> float | None:
    """A metadata file's date or time, as Unix time; None when it is not
    exactly one of the two shapes, or not a real date."""
    match = _DATE_RE.fullmatch(text)
    if match is None:
        return None
    parts = [int(p) if p is not None else 0 for p in match.groups()]
    try:
        return datetime(*parts, tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def read_moment(path: str) -> float | None:
    """The date or time in a metadata file, or None when there is none.
    Reads at most MAX_METADATA_BYTES, and a file that holds more is no
    metadata: a token file is never mistaken for one."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_METADATA_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_METADATA_BYTES:
        return None
    try:
        return parse_moment(raw.decode("ascii").strip())
    except UnicodeDecodeError:
        return None


def account_numbers(directory: str) -> list:
    """The account numbers that have a token file in a business's accounts
    directory (`claude_<n>`), by the files' names alone."""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(int(m.group(1)) for m in (_ACCOUNT_FILE_RE.fullmatch(n) for n in names) if m)


class CredentialBook:
    """Per (business, credential name): kind, last_ok, last_refused and its
    reason, recent refusals, and an expiry an OAuth answer gave. Thread-safe;
    capped at MAX_ENTRIES (the oldest-touched entries go first)."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict = {}

    def _entry(self, business: str, name: str, kind: str) -> dict:
        key = (business, name)
        entry = self._entries.get(key)
        if entry is None:
            if len(self._entries) >= MAX_ENTRIES:
                oldest = min(self._entries, key=lambda k: self._entries[k]["touched"])
                del self._entries[oldest]
            entry = {"kind": kind, "last_ok": None, "last_refused": None, "reason": None, "refusals": [], "expires_at": None,
                     "renews_at": None, "touched": 0.0}
            self._entries[key] = entry
        entry["kind"] = kind
        entry["touched"] = self._clock()
        return entry

    def ok(self, business: str, name: str, kind: str, expires_at: float | None = None, renews_at: float | None = None) -> None:
        if not _NAME_RE.fullmatch(name):
            return
        with self._lock:
            entry = self._entry(business, name, kind)
            entry["last_ok"] = self._clock()
            if expires_at is not None:
                entry["expires_at"] = expires_at
                entry["renews_at"] = renews_at

    def refused(self, business: str, name: str, kind: str, reason: str) -> None:
        if not _NAME_RE.fullmatch(name):
            return
        reason = reason if _REASON_RE.fullmatch(reason or "") else "refused"
        with self._lock:
            entry = self._entry(business, name, kind)
            now = self._clock()
            entry["last_refused"] = now
            entry["reason"] = reason
            entry["refusals"] = [t for t in entry["refusals"] if now - t < REFUSAL_WINDOW_SECONDS][-(MAX_REFUSALS_KEPT - 1):] + [now]

    def names(self, business: str) -> list:
        with self._lock:
            return sorted(name for owner, name in self._entries if owner == business)

    def held(self, business: str, name: str) -> dict | None:
        with self._lock:
            entry = self._entries.get((business, name))
            return dict(entry, refusals=list(entry["refusals"])) if entry else None


def describe(name: str, service: str, kind: str, present: bool, held: dict | None, now: float, expires_at: float | None = None,
             expiry: str = "unknown", issued_at: float | None = None, renews: str = "no") -> dict:
    """One entry of the `credentials` block: what is known, and nothing
    that is a value. `expiry` says where `expires_at` came from: `metadata`
    (the operator's file), `oauth` (the token answer), or `unknown`.
    `renews` is `auto` for a credential the broker renews itself (the
    Linear app's access token), else `no`."""
    held = held or {}
    if expires_at is None and held.get("expires_at") is not None:
        expires_at, expiry = held["expires_at"], "oauth"
    refusals = [t for t in held.get("refusals") or [] if 0 <= now - t < REFUSAL_WINDOW_SECONDS]
    return {
        "name": name, "service": service, "kind": kind, "present": bool(present),
        "last_ok": iso(held.get("last_ok")), "last_refused": iso(held.get("last_refused")), "refused_reason": held.get("reason"),
        "refusals_24h": len(refusals), "issued_at": iso(issued_at), "expires_at": iso(expires_at), "expiry": expiry if expires_at is not None else "unknown",
        "renews": renews, "renews_at": iso(held.get("renews_at")) if renews == "auto" else None,
    }
