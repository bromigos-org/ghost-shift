"""Reports about the agent system from a company's calls, for the account
broker (docs/meetings.md, "Complaints about the system").

A company's call can say something about the agent system itself ("the
brief missed our numbers again"). That is the system's work, and it lives in
one business's tracker, the system's home: no other
business's broker holds a credential for it, and none should. So the reports
travel the way holds do, by reading, never by writing:

  * **Kept** from the tick's report alone (`POST /v1/system/reports` on the
    main port, by the tick's identity token): its wrap-ups' reports, each
    already in our own words and naming nobody (scripts/agentlib/
    systemwork.py), keyed by the call and the line. Unlike holds a report
    is added, not replaced: it is kept KEEP_SECONDS from when it was first
    reported, so the home has a week to read it whatever this business's
    tick does. Every one of the week, as long as a peer can read them all in
    one answer (MAX_KEPT_BYTES); past that the oldest go first, and the log
    says how many (40 a business, without a word, until 2026-12-24).
  * **Served to the peers** read only, on the holds port (`GET
    /v1/system/reports`: business, identity, title, text, link, at), which
    the lab's network policy opens to the peer brokers alone.
  * **Read from the peers** every PULL_SECONDS (the holds peers,
    BROKER_HOLDS_PEERS), and handed to this broker's own tick
    (`GET /v1/system/pending`). Only the home's tick asks; it files each
    once, by its key.

Nothing here is a secret, and nothing is acted on here: the home's tick
decides. Standard library only; broker.py imports it.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request

KEEP_SECONDS = 7 * 86400
MAX_REPORTS = 40                  # of one call; a tick with more makes more calls
MAX_REPORTS_BYTES = 128 * 1024
MAX_PEER_BYTES = 512 * 1024
MAX_KEPT_BYTES = MAX_PEER_BYTES - 32 * 1024     # of everything this broker keeps: a peer reads it in one answer, or not at all
MAX_PENDING_BYTES = 960 * 1024    # of what the home's tick is handed; it reads 1 MiB
PULL_SECONDS = 30
PULL_TIMEOUT_SECONDS = 5
MAX_TITLE, MAX_TEXT = 200, 2500
FUTURE_SKEW_SECONDS = 300
_IDENTITY_RE = re.compile(r"meeting/20[0-9]{2}-[0-9]{2}-[0-9]{2}/L[0-9]{4,6}")
_LINK_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%#?=&+-]{0,400}")
_BUSINESS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _text(value, high: int, one_line: bool = False) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= high and not _CONTROL_RE.search(value)
            and not (one_line and ("\n" in value or "\r" in value)))


def checked(entry) -> dict | None:
    """One report ({identity, title, text, link}) of its shape, or None."""
    if not isinstance(entry, dict) or set(entry) != {"identity", "title", "text", "link"}:
        return None
    if not (isinstance(entry["identity"], str) and _IDENTITY_RE.fullmatch(entry["identity"])):
        return None
    if not _text(entry["title"], MAX_TITLE, one_line=True) or not _text(entry["text"], MAX_TEXT):
        return None
    if entry["link"] is not None and not (isinstance(entry["link"], str) and _LINK_RE.fullmatch(entry["link"])):
        return None
    return {"identity": entry["identity"], "title": entry["title"], "text": entry["text"], "link": entry["link"]}


def _size(entry: dict) -> int:
    return len(json.dumps(entry)) + 2


def parse_reports(body: bytes) -> list | None:
    """The tick's `{"schema": 1, "reports": [...]}`, every report of its
    shape, or None when the body is not that."""
    if len(body) > MAX_REPORTS_BYTES:
        return None
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "reports"} or data["schema"] != 1 or not isinstance(data["reports"], list):
        return None
    if len(data["reports"]) > MAX_REPORTS:
        return None
    out = [checked(entry) for entry in data["reports"]]
    return None if any(entry is None for entry in out) else out


def parse_peer_answer(raw: bytes, now: float) -> list | None:
    """A peer's `{"schema": 1, "reports": [{business, identity, title, text,
    link, at}]}`, or None. Each kept only while it is young enough."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("reports"), list):
        return None
    out = []
    for entry in data["reports"]:
        if not isinstance(entry, dict) or set(entry) != {"business", "identity", "title", "text", "link", "at"}:
            continue
        report = checked({k: entry[k] for k in ("identity", "title", "text", "link")})
        at = entry["at"]
        if (report is None or not isinstance(entry["business"], str) or not _BUSINESS_RE.fullmatch(entry["business"])
                or isinstance(at, bool) or not isinstance(at, (int, float)) or at > now + FUTURE_SKEW_SECONDS or at + KEEP_SECONDS <= now):
            continue
        out.append({"business": entry["business"], **report, "at": float(at)})
    return out


class Reports:
    """This broker's own businesses' reports (`own`, by business and
    identity) and its peers' (`peers`, by address, replaced by each read)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._own: dict[str, dict[str, dict]] = {}
        self._peers: dict[str, list] = {}
        self.dropped = 0        # reports younger than a week that went because no answer could hold them

    def add(self, business: str, reports: list, now: float) -> int:
        """Keeps the reports a business's tick sent; returns how many are new."""
        with self._lock:
            mine = self._own.setdefault(business, {})
            new = 0
            for report in reports:
                if report["identity"] not in mine:
                    new += 1
                    mine[report["identity"]] = dict(report, at=now)
                else:
                    mine[report["identity"]] = dict(report, at=mine[report["identity"]]["at"])
            self._sweep(now)
            return new

    def _sweep(self, now: float) -> None:
        for business, mine in list(self._own.items()):
            kept = {k: v for k, v in mine.items() if v["at"] + KEEP_SECONDS > now}
            self._own[business] = kept
        # The newest that fit in the one answer a peer reads.
        room = MAX_KEPT_BYTES
        for at, business, identity in sorted(((v["at"], b, k) for b, mine in self._own.items() for k, v in mine.items()), reverse=True):
            room -= _size({"business": business, **self._own[business][identity]})
            if room < 0:
                del self._own[business][identity]
                self.dropped += 1

    def own_view(self, now: float) -> list:
        """What a peer reads: every business's own reports still kept."""
        with self._lock:
            self._sweep(now)
            return [{"business": business, **{k: v[k] for k in ("identity", "title", "text", "link", "at")}}
                    for business, mine in sorted(self._own.items()) for v in sorted(mine.values(), key=lambda r: r["at"])]

    def set_peer(self, peer: str, reports: list) -> int:
        with self._lock:
            before = {(r["business"], r["identity"]) for r in self._peers.get(peer, [])}
            self._peers[peer] = list(reports)
            return sum(1 for r in reports if (r["business"], r["identity"]) not in before)

    def pending(self, now: float, own_businesses=()) -> tuple[list, int]:
        """What this broker's tick reads: the peers' reports still young
        enough, each once, never one of this broker's own businesses'; and
        how many more there are than one answer holds."""
        with self._lock:
            seen, out, room, left = set(), [], MAX_PENDING_BYTES, 0
            for peer in sorted(self._peers):
                for report in self._peers[peer]:
                    key = (report["business"], report["identity"])
                    if key in seen or report["business"] in own_businesses or report["at"] + KEEP_SECONDS <= now:
                        continue
                    seen.add(key)
                    given = {k: report[k] for k in ("business", "identity", "title", "text", "link")}
                    room -= _size(given)
                    if room < 0:
                        left += 1
                    else:
                        out.append(given)
            return out, left

    def counts(self) -> dict:
        with self._lock:
            return {"own": sum(len(m) for m in self._own.values()), "peers": sum(len(r) for r in self._peers.values())}


def fetch_peer(url: str) -> bytes:
    """A peer's reports (`GET <peer>/v1/system/reports`), at most
    MAX_PEER_BYTES; no redirect is followed. OSError when it cannot be read."""
    request = urllib.request.Request(url + "/v1/system/reports", method="GET", headers={"Accept": "application/json", "User-Agent": "agent-broker-system"})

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
    """Reads each peer's reports every PULL_SECONDS. A peer from before
    them (404) or one that does not answer keeps what it said last."""

    def __init__(self, reports: Reports, peers: tuple, log, clock=time.time, fetch=fetch_peer, every: float = PULL_SECONDS):
        self.reports, self.peers, self.log, self.clock, self.fetch, self.every = reports, peers, log, clock, fetch, every
        self._failing: set = set()
        self._stop = threading.Event()

    def pull_once(self) -> None:
        for peer in self.peers:
            now = self.clock()
            try:
                found = parse_peer_answer(self.fetch(peer), now)
            except OSError as error:
                found, reason = None, type(error).__name__
            else:
                reason = "not_reports"
            if found is None:
                if peer not in self._failing:
                    self._failing.add(peer)
                    self.log(time=_stamp(now), event="system_peer", decision="unreadable", peer=peer, reason=reason, kept=True)
                continue
            self._failing.discard(peer)
            new = self.reports.set_peer(peer, found)
            if new:
                self.log(time=_stamp(now), event="system_peer", decision="learned", peer=peer, reports=new)

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            try:
                self.pull_once()
            except Exception as error:  # noqa: BLE001  (the loop must outlive one bad pass)
                self.log(time=_stamp(self.clock()), event="system_peer", decision="failed", reason=type(error).__name__)

    def start(self) -> None:
        threading.Thread(target=self._loop, name="system_reports", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


def _stamp(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))
