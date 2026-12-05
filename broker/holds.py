"""Holds on Claude accounts that hit a usage limit, for the account broker
(docs/accounts.md, "When an account hits its limit"; docs/security.md,
"Holds on a limited account").

One Claude subscription can serve several businesses (the Claude pool), and
each business has a broker of its own. A run of one business that hits the
subscription's five-hour or weekly limit is reported in that business's
`Accounts` ledger; before holds, no other business knew, and its jobs
started on the used-up account and failed. A hold is the shared record:

  * **Recorded** from the tick's report alone (`POST /v1/holds` on the main
    port, by the tick's identity token): the business's limit reports that
    still count, each an account number, when its limit lifts (`until`), when
    it was reported, by what kind of run and which run. The tick sends the
    whole list every time, and it replaces what that business said before:
    a line deleted from the ledger is a hold lifted at the next tick.
  * **Keyed by the subscription, not the number.** The broker reads the
    reporting business's token file for that number and keeps
    `account_key(token)`: a SHA-256 of the token, cut to 128 bits. Another
    business's account with the same token is the same subscription, whatever
    number it has there; another subscription with the same number is not
    touched. The token itself is never kept, logged or sent; the key cannot
    be turned back into it (a setup token is long and random). Rotating an
    account's token makes a new key: its hold ends with it.
  * **Ends at the reset**, plus HOLD_MARGIN_SECONDS for clocks that differ,
    and never more than MAX_HOLD_SECONDS after it was reported or after now.
  * **Shared between brokers by reading, never by writing.** Each broker
    serves the holds its own businesses reported, read only, on a port of
    its own (`GET /v1/holds`: keys and end times, nothing else), and reads
    each peer the lab names (BROKER_HOLDS_PEERS) every PULL_SECONDS. No
    broker takes a hold from another's request: a hold exists only because
    some broker's own tick, by its identity token, reported it. A peer that
    does not answer keeps its last list, each hold still ending at its own
    time.

The broker then refuses a ticket and a redeem for a held account (409,
"account N is at its limit until HH:MM UTC"), and lists the holds that touch
a business's accounts in what its tick reads (`GET /v1/lead/pending`
`holds`), so its planner benches the account until then.

Standard library only; broker.py imports it.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

# After the reported reset, for clocks that differ by a little.
HOLD_MARGIN_SECONDS = 120
# A weekly window and an hour: what the planner believes of a line's `until`
# (scripts/agentlib/markers.py MAX_UNTIL).
MAX_HOLD_SECONDS = 7 * 86400 + 3600
# A report "at" more than this ahead of the broker's clock is refused.
FUTURE_SKEW_SECONDS = 300
MAX_REPORTS = 99
MAX_HOLDS = 400
MAX_PEERS = 8
MAX_PEER_BYTES = 64 * 1024
PULL_SECONDS = 30
PULL_TIMEOUT_SECONDS = 3
KINDS = ("work", "schedule", "review")

_STAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_KEY_RE = re.compile(r"[0-9a-f]{32}")
_PEER_RE = re.compile(r"http://[a-z0-9]([a-z0-9.-]{0,198}[a-z0-9])?:[0-9]{4,5}")
_BUSINESS_RE = re.compile(r"[a-z][a-z0-9_-]{0,47}")


class HoldsError(ValueError):
    """A configuration the broker does not start with."""


def account_key(token: str) -> str:
    """The subscription a token signs in as, as a key a hold is kept under:
    the same token in any business and any broker gives the same key."""
    return hashlib.sha256(b"claude-hold.v1|" + token.encode("utf-8")).hexdigest()[:32]


def stamp(moment: float) -> str:
    return datetime.fromtimestamp(int(moment), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment(value) -> float | None:
    """A `YYYY-MM-DDTHH:MM:SSZ` stamp as a Unix time, or None."""
    if not isinstance(value, str) or not _STAMP_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def refusal(account: int, until: float, now: float) -> str:
    """What a job is told: `account 2 is at its limit until 14:05 UTC`, and
    the day when it is not today's."""
    end, today = datetime.fromtimestamp(int(until), timezone.utc), datetime.fromtimestamp(int(now), timezone.utc)
    when = end.strftime("%H:%M UTC") + ("" if end.date() == today.date() else end.strftime(" on %Y-%m-%d"))
    return f"account {int(account)} is at its limit until {when}"


@dataclass(frozen=True)
class Report:
    """One limit report as the tick sent it, held to its shape."""
    account: int
    until: float   # when the limit lifts, as reported
    at: float      # when it was reported
    by: str        # work, schedule or review
    run: int


def parse_reports(body: bytes, now: float) -> list | None:
    """The tick's `{"schema": 1, "holds": [{"account", "until", "at", "by",
    "run"}]}`, each field of its kind; None for anything else (the whole
    request is refused). A report whose limit has already lifted is left out,
    and so is one whose `until` is not after its `at`, or is more than
    MAX_HOLD_SECONDS after it or after now: the planner does not believe
    those either."""
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "holds"} or data["schema"] != 1:
        return None
    items = data["holds"]
    if not isinstance(items, list) or len(items) > MAX_REPORTS:
        return None
    out = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"account", "until", "at", "by", "run"}:
            return None
        account, run, by = item["account"], item["run"], item["by"]
        until, at = moment(item["until"]), moment(item["at"])
        if (isinstance(account, bool) or not isinstance(account, int) or not 1 <= account <= 99 or isinstance(run, bool) or not isinstance(run, int)
                or not 0 < run < 10 ** 15 or by not in KINDS or until is None or at is None):
            return None
        if at > now + FUTURE_SKEW_SECONDS:
            return None
        if until <= now or until <= at or until > at + MAX_HOLD_SECONDS or until > now + MAX_HOLD_SECONDS:
            continue
        out.append(Report(account, until, at, by, run))
    return out


def parse_peers(value: str) -> tuple:
    """BROKER_HOLDS_PEERS: the other brokers that share Claude accounts with
    this one, comma-separated, each `http://<cluster host>:<holds port>`; ''
    for none."""
    peers = tuple(part.strip().rstrip("/") for part in (value or "").split(",") if part.strip())
    if len(peers) > MAX_PEERS or len(set(peers)) != len(peers) or not all(_PEER_RE.fullmatch(peer) for peer in peers):
        raise HoldsError(f"BROKER_HOLDS_PEERS lists at most {MAX_PEERS} different addresses, each http://<host>:<port>, separated by commas")
    return peers


def parse_peer_answer(raw: bytes, now: float) -> dict | None:
    """A peer's `{"schema": 1, "holds": [{"key", "until"}]}` as {key: until},
    the ended ones left out; None for anything else, or for a hold that ends
    later than any hold can (the whole answer is then not believed)."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "holds"} or data["schema"] != 1 or not isinstance(data["holds"], list):
        return None
    if len(data["holds"]) > MAX_HOLDS:
        return None
    out: dict[str, float] = {}
    for item in data["holds"]:
        if not isinstance(item, dict) or set(item) != {"key", "until"} or not isinstance(item["key"], str) or not _KEY_RE.fullmatch(item["key"]):
            return None
        until = moment(item["until"])
        if until is None or until > now + MAX_HOLD_SECONDS + HOLD_MARGIN_SECONDS + FUTURE_SKEW_SECONDS:
            return None
        if until > now:
            out[item["key"]] = max(until, out.get(item["key"], 0.0))
    return out


@dataclass(frozen=True)
class Hold:
    """A hold this broker's own tick reported: what it is kept under, when it
    ends (the reset and the margin), and what the report said."""
    key: str
    until: float
    account: int
    at: float
    by: str
    run: int


class Holds:
    """Every hold this broker obeys: its own businesses' (`own`, by business,
    replaced whole by each report) and its peers' (`peers`, by address,
    replaced whole by each successful read). Thread-safe."""

    def __init__(self):
        self._lock = threading.Lock()
        self._own: dict[str, dict[str, Hold]] = {}
        self._peers: dict[str, dict[str, float]] = {}

    # ------------------------------------------------------------ writing

    def replace(self, business: str, holds: list, now: float) -> tuple:
        """The business's holds are now `holds` (one per key, the latest
        end). (recorded: holds new or changed, lifted: holds no longer
        reported that had not ended)."""
        merged: dict[str, Hold] = {}
        for hold in holds:
            if hold.until > now and (hold.key not in merged or hold.until > merged[hold.key].until):
                merged[hold.key] = hold
        with self._lock:
            before = {k: h for k, h in self._own.get(business, {}).items() if h.until > now}
            if merged:
                self._own[business] = merged
            else:
                self._own.pop(business, None)
        recorded = [h for k, h in merged.items() if k not in before or before[k].until != h.until]
        lifted = [h for k, h in before.items() if k not in merged]
        return recorded, lifted

    def set_peer(self, peer: str, holds: dict, now: float) -> tuple:
        """What `peer` holds is now `holds` ({key: until}). (new keys, keys
        no longer held)."""
        with self._lock:
            before = {k: u for k, u in self._peers.get(peer, {}).items() if u > now}
            self._peers[peer] = {k: u for k, u in holds.items() if u > now}
        return sorted(set(holds) - set(before)), sorted(set(before) - set(holds))

    def sweep(self, now: float) -> list:
        """Drop what has ended. Returns the own holds that ended, for the log."""
        ended = []
        with self._lock:
            for business in list(self._own):
                keep = {}
                for key, hold in self._own[business].items():
                    if hold.until > now:
                        keep[key] = hold
                    else:
                        ended.append((business, hold))
                if keep:
                    self._own[business] = keep
                else:
                    del self._own[business]
            for peer in list(self._peers):
                self._peers[peer] = {k: u for k, u in self._peers[peer].items() if u > now}
        return ended

    # ------------------------------------------------------------ reading

    def until(self, key: str, now: float) -> float | None:
        """When the hold on this subscription ends, the latest of every
        business's and peer's; None when it is not held."""
        with self._lock:
            ends = [hold.until for holds in self._own.values() for k, hold in holds.items() if k == key]
            ends += [holds[key] for holds in self._peers.values() if key in holds]
        latest = max((end for end in ends if end > now), default=None)
        return latest

    def own_view(self, now: float) -> list:
        """What a peer reads: this broker's own holds that have not ended,
        [{key, until}], one per key, the latest end; nothing else."""
        out: dict[str, float] = {}
        with self._lock:
            for holds in self._own.values():
                for key, hold in holds.items():
                    if hold.until > now:
                        out[key] = max(hold.until, out.get(key, 0.0))
        return [{"key": key, "until": stamp(until)} for key, until in sorted(out.items())][:MAX_HOLDS]

    def counts(self, now: float) -> dict:
        with self._lock:
            own = sum(1 for holds in self._own.values() for hold in holds.values() if hold.until > now)
            peers = sum(1 for holds in self._peers.values() for until in holds.values() if until > now)
        return {"own": own, "peers": peers}

    # ------------------------------------------------------------ state.py

    def snapshot(self, now: float) -> dict:
        """For the state file: keys, end times and what each report said
        (numbers, kinds, runs); never a token."""
        with self._lock:
            own = {business: [{"key": h.key, "until": h.until, "account": h.account, "at": h.at, "by": h.by, "run": h.run}
                              for h in holds.values() if h.until > now] for business, holds in self._own.items()}
            peers = {peer: {k: u for k, u in holds.items() if u > now} for peer, holds in self._peers.items()}
        return {"own": {b: v for b, v in own.items() if v}, "peers": {p: v for p, v in peers.items() if v}}

    def restore(self, data: dict, now: float) -> int:
        """Read a snapshot back, held to its shape; what has ended is left
        out. Returns how many holds were restored."""
        own, peers = data.get("own", {}), data.get("peers", {})
        if not isinstance(own, dict) or not isinstance(peers, dict):
            raise ValueError("holds")
        count = 0
        with self._lock:
            for business, items in own.items():
                if not isinstance(business, str) or not _BUSINESS_RE.fullmatch(business) or not isinstance(items, list):
                    raise ValueError("holds")
                for item in items[:MAX_HOLDS]:
                    key, until = item.get("key"), item.get("until")
                    if (not isinstance(key, str) or not _KEY_RE.fullmatch(key) or not isinstance(until, (int, float)) or isinstance(until, bool)
                            or until > now + MAX_HOLD_SECONDS + HOLD_MARGIN_SECONDS + FUTURE_SKEW_SECONDS):
                        raise ValueError("holds")
                    if until <= now:
                        continue
                    hold = Hold(key, float(until), int(item.get("account", 0)), float(item.get("at", 0)), str(item.get("by", ""))[:10],
                                int(item.get("run", 0)))
                    self._own.setdefault(business, {})[key] = hold
                    count += 1
            for peer, items in peers.items():
                if not isinstance(peer, str) or not _PEER_RE.fullmatch(peer) or not isinstance(items, dict):
                    raise ValueError("holds")
                for key, until in list(items.items())[:MAX_HOLDS]:
                    if (not isinstance(key, str) or not _KEY_RE.fullmatch(key) or not isinstance(until, (int, float)) or isinstance(until, bool)
                            or until > now + MAX_HOLD_SECONDS + HOLD_MARGIN_SECONDS + FUTURE_SKEW_SECONDS):
                        raise ValueError("holds")
                    if until > now:
                        self._peers.setdefault(peer, {})[key] = float(until)
                        count += 1
        return count


def fetch_peer(url: str) -> bytes:
    """A peer's own holds (`GET <peer>/v1/holds`), at most MAX_PEER_BYTES;
    no redirect is followed. OSError when it cannot be read."""
    request = urllib.request.Request(url + "/v1/holds", method="GET", headers={"Accept": "application/json", "User-Agent": "agent-broker-holds"})

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    with opener.open(request, timeout=PULL_TIMEOUT_SECONDS) as answer:
        if answer.status != 200:
            raise OSError(f"status {answer.status}")
        raw = answer.read(MAX_PEER_BYTES + 1)
    if len(raw) > MAX_PEER_BYTES:
        raise OSError("too large")
    return raw


class Puller:
    """Reads each peer's holds every PULL_SECONDS, and sweeps what ended.
    `describe(key)` names this broker's accounts a key is, for the log:
    [(business, account)]."""

    def __init__(self, holds: Holds, peers: tuple, describe, log, clock=time.time, fetch=fetch_peer, every: float = PULL_SECONDS):
        self.holds, self.peers, self.describe, self.log, self.clock, self.fetch, self.every = holds, peers, describe, log, clock, fetch, every
        self._failing: set = set()
        self._stop = threading.Event()

    def pull_once(self) -> None:
        for peer in self.peers:
            now = self.clock()
            try:
                found = parse_peer_answer(self.fetch(peer), now)
            except OSError as error:
                if peer not in self._failing:
                    self._failing.add(peer)
                    self.log(time=stamp(now), event="hold_peer", decision="unreadable", peer=peer, reason=type(error).__name__,
                             kept=True)
                continue
            if found is None:
                if peer not in self._failing:
                    self._failing.add(peer)
                    self.log(time=stamp(now), event="hold_peer", decision="unreadable", peer=peer, reason="not_holds", kept=True)
                continue
            if peer in self._failing:
                self._failing.discard(peer)
                self.log(time=stamp(now), event="hold_peer", decision="readable", peer=peer)
            added, gone = self.holds.set_peer(peer, found, now)
            for key in added:
                for business, account in self.describe(key):
                    self.log(time=stamp(now), event="hold", decision="learned", peer=peer, business=business, account=account,
                             until=stamp(found[key]))
            for key in gone:
                for business, account in self.describe(key):
                    self.log(time=stamp(now), event="hold", decision="lifted", reason="peer_no_longer_holds", peer=peer, business=business,
                             account=account)
        now = self.clock()
        for business, hold in self.holds.sweep(now):
            self.log(time=stamp(now), event="hold", decision="ended", business=business, account=hold.account, until=stamp(hold.until))

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            try:
                self.pull_once()
            except Exception as error:  # noqa: BLE001  (the loop must outlive one bad pass)
                self.log(time=stamp(self.clock()), event="hold_peer", decision="failed", reason=type(error).__name__)

    def start(self) -> None:
        threading.Thread(target=self._loop, name="holds", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


class HoldsPort:
    """What the holds listener serves (BROKER_HOLDS_PORT): GET /v1/holds,
    this broker's own holds as keys and end times, and nothing else. A port
    of its own so that the lab's network policy can let the peer brokers
    reach this and nothing else of the broker. Nothing here holds a secret
    or a business's name; anyone who can connect may read."""

    def __init__(self, holds: Holds, log, clock=time.time):
        self.holds, self.log, self.clock = holds, log, clock

    def body_limit(self, method: str, target: str) -> int:
        return 1024   # nothing here reads a body; a small one is answered 405, not cut off

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if target != "/v1/holds":
            return 404, {"error": "not found"}
        if method != "GET":
            return 405, {"error": "method not allowed"}
        return 200, {"schema": 1, "holds": self.holds.own_view(self.clock())}
