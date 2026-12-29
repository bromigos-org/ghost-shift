"""Each Claude account's own usage, read from Anthropic by the account broker
(docs/accounts.md, "The plan's own reading"; field research 2026-12-14,
idea 6: route on each account's real usage window).

Until this, the planner knew an account's use only from what our own runs
reported (the Accounts ledger's usage lines, written when a run on the
account ended). An account no run had touched had no reading, an old one
was all there was after a quiet day, and use from outside the fleet (the
owner's and the builders' own Claude Code sessions on the same
subscription) showed only on the next run. Claude Code's `/usage` view reads
the plan's windows from Anthropic instead: `GET
https://api.anthropic.com/api/oauth/usage` with the account's OAuth token
and the `oauth-2025-04-20` beta, which answers each window's share used and
its reset, without spending a turn:

    {"five_hour": {"utilization": 37.0, "resets_at": "2026-12-14T21:00:00+00:00"},
     "seven_day": {"utilization": 81.0, "resets_at": "2026-12-15T17:00:00+00:00"},
     "seven_day_opus": {...} | null, ...}

`utilization` is a percentage (0-100). The same read is in Hermes
(agent/account_usage.py `_fetch_anthropic_account_usage`, MIT), which this
follows.

The broker holds the tokens, so the broker reads: `Reader` reads each
subscription (keyed as holds.py keys a hold, so a token two businesses share
is read once) at most every READ_SECONDS, on a thread of its own, and keeps
the last reading in memory. The tick's `GET /v1/lead/pending` answer carries
the business's accounts' readings (`usage`), and those it could not read and
why (`usage_unread`); the planner takes a reading newer than the ledger's
line for that window over it (planner.py `apply_plan_usage`).

The week the planner weighs is the binding one: the larger of `seven_day`
and `seven_day_opus` (the fleet writes on Opus; a model's own week caps it
before the plan's does), with that window's reset.

A token from `claude setup-token` is made for inference alone, and the
usage read answers it 403 ("does not meet scope requirement user:profile";
every account in the lab, 2026-12-15). Such a subscription is read the way
Claude Code itself learns its windows while it works: every inference answer
carries them in its headers (`anthropic-ratelimit-unified-5h-utilization`,
`-5h-reset`, `-7d-utilization`, `-7d-reset`; utilization a fraction, reset a
Unix time), which the CLI turns into the `rate_limit_event` our runs already
report (agentlib/usage.py, seen with a setup-token on 2026-11-28). So after a
refusal the reader pings instead (`ping_usage`): one request of the smallest
kind (PING_MODEL, one output token, a one-word prompt) every PING_SECONDS,
whose headers are the reading. The 403 read is tried again after
REFUSED_SECONDS, in case the token is replaced by one that may read usage.
BROKER_USAGE_PING=off turns the ping off.

What it never does: keep, log or send a token (a reading is numbers and
times, by account number); retry a refusal fast (401 or 403: the token
cannot read usage, asked again after REFUSED_SECONDS; any other failure
after FAILED_SECONDS). A refusal changes nothing else: the account still
works for runs, and the planner falls back to the ledger's readings.

Standard library only.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
BETA = "oauth-2025-04-20"
# How often a subscription is read when the last read worked, and the loop's pace.
READ_SECONDS = 300
LOOP_SECONDS = 60
# After a refusal (the token may not read usage) and after any other failure.
REFUSED_SECONDS = 6 * 3600
FAILED_SECONDS = 900
TIMEOUT_SECONDS = 10
MAX_ANSWER_BYTES = 64 * 1024
# The windows the planner weighs: the five-hour one, and the week (the
# binding one of the plan's and Opus's own).
WEEKS = ("seven_day", "seven_day_opus")
WINDOWS = ("five_hour", "seven_day")
# The ping (`ping_usage`), for a token the usage read refuses: one minimal
# inference request every PING_SECONDS, read for its rate-limit headers.
MESSAGES_URL = "https://api.anthropic.com/v1/messages"
PING_SECONDS = 1800
PING_MODEL = "claude-haiku-4-5"
# Claude Code's own words: a subscription's OAuth token is for Claude Code.
PING_SYSTEM = "You are Claude Code, Anthropic's official CLI for Claude."
HEADER = "anthropic-ratelimit-unified-"


def stamp(moment: float) -> str:
    return datetime.fromtimestamp(int(moment), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(value) -> float | None:
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def parse_usage(raw: bytes, now: float) -> dict | None:
    """Anthropic's answer as {window: (share used 0..1, reset as a Unix
    time)} for WINDOWS, the week the binding one of WEEKS; a window with no
    reading, or one that has reset, left out. None when the answer is not
    that shape at all."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    found = {}
    for name in ("five_hour",) + WEEKS:
        window = data.get(name)
        if not isinstance(window, dict):
            continue
        used, resets = window.get("utilization"), _moment(window.get("resets_at"))
        if isinstance(used, bool) or not isinstance(used, (int, float)) or resets is None or resets <= now or resets > now + 8 * 86400:
            continue
        found[name] = (min(max(float(used), 0.0), 100.0) / 100, resets)
    weeks = [found[name] for name in WEEKS if name in found]
    out = {}
    if "five_hour" in found:
        out["five_hour"] = found["five_hour"]
    if weeks:
        out["seven_day"] = max(weeks, key=lambda pair: pair[0])
    if not out and not any(isinstance(data.get(name), dict) for name in ("five_hour",) + WEEKS):
        return None
    return out


def _send(url: str, headers: dict, timeout: float) -> tuple:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:  # noqa: S310 - a fixed https address
            return answer.status, answer.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, error.read(MAX_ANSWER_BYTES + 1) if error.fp else b""


def read_usage(token: str, send=_send, now: float | None = None) -> tuple:
    """(status, windows or None, why): one read of the plan's usage with the
    account's own token. `why` is a word for the log: ok, refused, scope,
    not_usage, unreachable."""
    now = time.time() if now is None else now
    headers = {"Authorization": f"Bearer {token}", "anthropic-beta": BETA, "Accept": "application/json", "User-Agent": "agent-broker"}
    try:
        status, raw = send(USAGE_URL, headers, TIMEOUT_SECONDS)
    except (OSError, ValueError):
        return 0, None, "unreachable"
    if status in (401, 403):
        # A token made for inference alone may lack the scope the read needs.
        return status, None, "scope" if b"scope" in (raw or b"")[:4096].lower() else "refused"
    if status != 200 or len(raw) > MAX_ANSWER_BYTES:
        return status, None, "not_usage"
    windows = parse_usage(raw, now)
    return (200, windows, "ok") if windows is not None else (200, None, "not_usage")


def parse_headers(headers, now: float) -> dict | None:
    """An inference answer's rate-limit headers as {window: (share used,
    reset as a Unix time)}: `five_hour` from `-5h-`, `seven_day` from `-7d-`;
    a window whose utilization is not a number in 0..5 or whose reset is not
    within eight days ahead left out. None when neither is there."""
    def get(name):
        value = headers.get(HEADER + name) if hasattr(headers, "get") else None
        return value.strip() if isinstance(value, str) else None
    out = {}
    for window, tag in (("five_hour", "5h"), ("seven_day", "7d")):
        used, reset = get(f"{tag}-utilization"), get(f"{tag}-reset")
        try:
            share, resets = float(used), float(reset)
        except (TypeError, ValueError):
            continue
        if share != share or not 0 <= share <= 5 or not now < resets <= now + 8 * 86400:
            continue
        out[window] = (min(share, 5.0), resets)
    return out or None


def _post(url: str, headers: dict, body: bytes, timeout: float) -> tuple:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:  # noqa: S310 - a fixed https address
            return answer.status, dict(answer.headers.items())
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()) if error.headers else {}


def ping_usage(token: str, post=_post, now: float | None = None, model: str = PING_MODEL) -> tuple:
    """(status, windows or None, why): one minimal inference request with
    the account's own token (one output token, a one-word prompt), read for
    its rate-limit headers. A refusal for the limit (429) carries them too.
    `why`: ok, refused, no_headers, unreachable."""
    now = time.time() if now is None else now
    headers = {"Authorization": f"Bearer {token}", "anthropic-beta": BETA, "anthropic-version": "2023-06-01",
               "content-type": "application/json", "User-Agent": "agent-broker"}
    body = json.dumps({"model": model, "max_tokens": 1, "system": PING_SYSTEM,
                       "messages": [{"role": "user", "content": "ok"}]}, separators=(",", ":")).encode()
    try:
        status, answer = post(MESSAGES_URL, headers, body, TIMEOUT_SECONDS)
    except (OSError, ValueError):
        return 0, None, "unreachable"
    lowered = {str(k).lower(): v for k, v in (answer or {}).items()}
    windows = parse_headers(lowered, now)
    if windows is not None and status in (200, 429):
        return status, windows, "ok"
    if status in (401, 403):
        return status, None, "refused"
    return status, None, "no_headers"


@dataclass
class Reading:
    read_at: float = 0.0  # when it was last read, worked or not
    windows: dict = field(default_factory=dict)  # the last good reading's windows
    good_at: float = 0.0  # when that good reading was taken
    status: int = 0
    why: str = ""
    next_at: float = 0.0
    # Until when the subscription is read by its ping (`ping_usage`): the usage read refused its token.
    ping_until: float = 0.0


class Reader:
    """The broker's readings of every subscription it holds a token for.
    `tokens()` gives [(business, account, token, key)]: key is holds.py
    `account_key(token)`, so a subscription two businesses share is read
    once."""

    def __init__(self, tokens, log, clock=time.time, send=_send, every: float = LOOP_SECONDS, post=_post, ping: bool = True,
                 ping_model: str = PING_MODEL):
        self.tokens, self.log, self.clock, self.send, self.every = tokens, log, clock, send, every
        # The ping for a token the usage read refuses (`ping_usage`); off: such an account stays unread.
        self.post, self.ping, self.ping_model = post, ping, ping_model
        self._lock = threading.Lock()
        self._readings: dict[str, Reading] = {}
        self._stop = threading.Event()

    def read_once(self) -> None:
        now = self.clock()
        seen: dict = {}
        for business, account, token, key in self.tokens():
            seen.setdefault(key, []).append((business, account, token))
        for key, owners in seen.items():
            with self._lock:
                reading = self._readings.setdefault(key, Reading())
                due = reading.next_at <= now
            if not due:
                continue
            pinging = self.ping and reading.ping_until > now
            if not pinging:
                status, windows, why = read_usage(owners[0][2], self.send, now)
                if why in ("refused", "scope") and self.ping:
                    # A token for inference alone: its windows from a ping's headers, until the read is tried again.
                    with self._lock:
                        reading.ping_until = now + REFUSED_SECONDS
                    pinging = True
            if pinging:
                status, windows, why = ping_usage(owners[0][2], self.post, now, self.ping_model)
                why = "ok" if why == "ok" else f"ping_{why}"
            now = self.clock()
            with self._lock:
                changed = why != reading.why
                reading.read_at, reading.status, reading.why = now, status, why
                if windows is not None:
                    reading.windows, reading.good_at = windows, now
                reading.next_at = now + ((PING_SECONDS if pinging else READ_SECONDS) if why == "ok"
                                         else REFUSED_SECONDS if why in ("refused", "scope", "ping_refused") else FAILED_SECONDS)
            if changed or why != "ok":
                for business, account, _token in owners:
                    self.log(time=stamp(now), event="plan_usage", decision="read" if why == "ok" else "unread", reason=why, status=status,
                             business=business, account=account,
                             **{name: round(used * 100, 1) for name, (used, _resets) in (windows or {}).items()})
        with self._lock:
            for key in [k for k in self._readings if k not in seen]:
                del self._readings[key]

    def for_business(self, accounts: list, now: float) -> tuple:
        """([{account, window, utilization, resets_at, read_at}], [{account,
        why, status}]) for the tick: `accounts` is [(number, key)]. A
        window that has reset since is left out; an account never read, or
        whose last read failed, is in the second list (with its last good
        windows still in the first while they hold)."""
        readings, unread = [], []
        with self._lock:
            for number, key in accounts:
                reading = self._readings.get(key) if key else None
                if reading is None:
                    unread.append({"account": int(number), "why": "not_read_yet", "status": 0})
                    continue
                for name, (used, resets) in sorted(reading.windows.items()):
                    if resets > now:
                        readings.append({"account": int(number), "window": name, "utilization": round(used, 4), "resets_at": stamp(resets),
                                         "read_at": stamp(reading.good_at)})
                if reading.why != "ok":
                    unread.append({"account": int(number), "why": reading.why or "not_read_yet", "status": int(reading.status)})
        return readings, unread

    def _loop(self) -> None:
        while True:
            try:
                self.read_once()
            except Exception as error:  # noqa: BLE001  (the loop must outlive one bad pass)
                self.log(time=stamp(self.clock()), event="plan_usage", decision="failed", reason=type(error).__name__)
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        threading.Thread(target=self._loop, name="plan_usage", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
