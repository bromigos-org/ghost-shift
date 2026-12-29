"""An outward action needs a person's recorded yes (docs/security.md, "A yes
for what goes outside"; ticket 3311, the owner's answer on ticket 593, 15
December 2026: "Make the broker the only approval authority").

An outward action is one by which a ghost, a job or the mail keeper sends or
posts something outside the company: an act marked `outward` (acts.py), a
Google act that reaches someone outside the company's own domains
(google_desk.py), and a mail the keeper sends on a standing rule
(mail_desk.py). Each needs a person's recorded yes: the owner's answer to the request the
broker opened (broker.py SessionPort._approval), or his Send on the mail ask.
A switch, a rule, or words in a chat, a ticket or a card are not a yes.

He says how long it lasts: this once, for this task, or until he
takes it back. The session store keeps the two that last (sessions/yeses.py)
and the broker asks it at every outward action (`lasting`), so one taken back
counts at once; a store that does not answer is no yes. What is money, a
secret or a deletion is asked every time, whatever stands (acts.py
`always_asks`).

A yes covers whom it was given to, so the broker says who is asking, from what
it checked itself and never from what a run says: a scheduled job by the name
in the tick's own keys (`schedule/<job>/<run>`; the tick's identity token was
verified), a ghost by the session its grant was issued for (`knows`: the
grant names the ticket or the job, fixed when the run's identity token was
verified), the mail keeper by its route. The store then finds which ghost the
ticket's session is.

BROKER_OUTWARD_YES says what happens to one without it, for every company of
this broker (the lab runs a broker per company):

  * `record` (the default): it goes ahead as before, and the broker writes
    down that it would have been refused;
  * `enforce`: it is refused, `approval_needed`, before anything is held or
    sent.

The record is `outward-yes.jsonl` in the state directory, one line per
action, and a line in the broker's log: when, the company, which desk, the
act, the run, and how it ended. Never an argument, an address, a title or an
answer. At start the log has the totals of the last SUMMARY_DAYS days, so a
restart hides nothing. The record is for people to read before `enforce` is
turned on; nothing is decided from it.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
from collections import Counter, OrderedDict
from datetime import datetime, timedelta, timezone

__all__ = ["StoreYeses", "OutwardYes", "MODES", "NEEDED", "RECORD_NAME", "read_mode"]

MODES = ("record", "enforce")
NEEDED = "approval_needed"
RECORD_NAME = "outward-yes.jsonl"
SUMMARY_DAYS = 7
MAX_RECORD_BYTES = 4 * 1024 * 1024
MAX_ASKERS = 2048
_YES_RE = re.compile(r"yes_[0-9a-f]{24}")
_KEYS = ("at", "business", "via", "act", "run", "result")


def read_mode(value: str) -> str:
    """BROKER_OUTWARD_YES as written; unset is `record`. Anything else is an
    error, so a misspelt `enforce` stops the start instead of letting
    everything through."""
    value = (value or "").strip()
    if value and value not in MODES:
        raise ValueError(f"BROKER_OUTWARD_YES is {' or '.join(MODES)}")
    return value or MODES[0]


def _utc(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StoreYeses:
    """The yeses that last, as the session store keeps them: asked as the
    broker's relay writer (broker.py SessionsRelay), never remembered here."""

    def __init__(self, relay, timeout: float = 10.0):
        self.relay, self.timeout = relay, timeout

    def __call__(self, business: str, what: str, by: str, task: str) -> dict | None:
        token = self.relay.token() if self.relay.url else None
        if token is None:
            return None
        url = self.relay.url.rsplit("/v1/", 1)[0] + "/v1/yeses?" + urllib.parse.urlencode({"what": what, "by": by, "task": task})
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.relay.send(url, headers, None, self.timeout, method="GET")
            found = json.loads(raw).get("yes") if status == 200 else None
        except Exception:   # noqa: BLE001  (a store that is away, or an answer of another shape, is no yes)
            return None
        return found if isinstance(found, dict) and _YES_RE.fullmatch(str(found.get("id"))) and found.get("lasts") in ("task", "always") else None


    def tell(self, business: str, use: dict) -> None:
        """One outward action, for the founders' list (sessions/yeses.py
        `used`): which act, in plain words, for whom, and the yes that let it
        through, or that it had none. From a thread of its own: the act never
        waits for it, and a store that is away only misses a count."""
        def send():
            token = self.relay.token() if self.relay.url else None
            if token is None:
                return
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                       "User-Agent": "agent-broker"}
            try:
                self.relay.send(self.relay.url.rsplit("/v1/", 1)[0] + "/v1/yeses/use", headers,
                                json.dumps(use, separators=(",", ":")).encode("ascii"), self.timeout, method="POST")
            except Exception:   # noqa: BLE001
                pass
        threading.Thread(target=send, name="outward-yes", daemon=True).start()


class OutwardYes:
    def __init__(self, mode: str = MODES[0], state_dir: str = "", clock=time.time, log=lambda **fields: None, kept=None, tell=None):
        self.mode, self.clock, self.log = read_mode(mode), clock, log
        # (business, what, by, task) -> the yes that covers this asker now, or None (StoreYeses).
        self.kept = kept or (lambda business, what, by, task: None)
        self._askers: OrderedDict = OrderedDict()      # (business, run) -> (by, task): a ghost's run, from its grant (`knows`)
        # (business, one use) -> the founders' list in the store hears of it (StoreYeses.tell).
        self.tell = tell or (lambda business, use: None)
        self.path = os.path.join(state_dir, RECORD_NAME) if state_dir else ""
        self._lock = threading.Lock()

    @property
    def enforcing(self) -> bool:
        return self.mode == "enforce"

    def _use(self, business: str, via: str, act: str, run: str, says: str, asks: str = "", yes: str = "", refused: bool = False) -> None:
        by, task = self._asker(business, run)
        self.tell(business, {"what": f"{via}:{act}", "by": by, "task": task, "says": " ".join(str(says or act.replace("_", " ")).split())[:200], "asks": asks,
                             "yes": yes or None, "refused": refused, "at": _utc(self.clock())})

    def knows(self, business: str, run: str, anchor: str, kind: str) -> None:
        """Whose run this is, from its grant: a scheduled job's own session
        (`schedule:<job>`) or a ghost's ticket. Said by the port that checked
        the grant, before the run's act; kept in memory for the runs at work."""
        job = kind != "fleet_task" and re.fullmatch(r"schedule:[a-z0-9][a-z0-9-]{0,62}", anchor)
        with self._lock:
            self._askers[(business, run)] = (anchor, "") if job else ("ghost", anchor if kind == "fleet_task" else "")
            self._askers.move_to_end((business, run))
            while len(self._askers) > MAX_ASKERS:
                self._askers.popitem(last=False)

    def _asker(self, business: str, run: str) -> tuple:
        with self._lock:
            return self._askers.get((business, run)) or (by_of(run), "")

    def lasting(self, business: str, via: str, act: str, run: str, says: str = "") -> bool:
        """Whether a yes an owner gave to whoever is asking (its ticket, its
        job, the ghost, the mail keeper, or apart the whole lab) covers this
        act now. Each use is a line in the log."""
        found = self.kept(business, f"{via}:{act}", *self._asker(business, run))
        if found is None:
            return False
        self.log(event="outward_yes", business=business, via=via, act=act, run=str(run)[:200], yes=found["id"], lasts=found["lasts"])
        self._use(business, via, act, run, says, yes=found["id"])
        return True

    def refused(self, business: str, via: str, act: str, run: str, says: str = "", asks: str = "") -> None:
        """One refused for want of a yes, where nobody could be asked: the
        founders' list shows what would let it through."""
        self._use(business, via, act, run, says, asks=asks, refused=True)

    def record(self, business: str, via: str, act: str, run: str, result: str, says: str = "", asks: str = "") -> None:
        """One outward action that had no yes and went ahead (`record` mode).
        Never raises: writing it down must not change what happens."""
        self._use(business, via, act, run, says, asks=asks)
        line = {"at": _utc(self.clock()), "business": business, "via": via, "act": str(act)[:64], "run": str(run)[:200], "result": str(result)[:40]}
        try:
            self.log(event="outward_yes", would="refuse", **{k: v for k, v in line.items() if k != "at"})
            if self.path:
                with self._lock:
                    # Past its size the older half goes: the record is days, not years.
                    if os.path.exists(self.path) and os.path.getsize(self.path) > MAX_RECORD_BYTES:
                        self._rewrite(self._lines()[-5000:])
                    with open(os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a", encoding="ascii") as handle:
                        handle.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
        except OSError as error:
            self.log(event="outward_yes", would="refuse", write_failed=type(error).__name__)

    def totals(self, days: int = SUMMARY_DAYS) -> list:
        """[{business, via, act, run's job, result, count}], the most first."""
        since = _utc((datetime.fromtimestamp(self.clock(), timezone.utc) - timedelta(days=days)).timestamp())
        with self._lock:
            lines = self._lines()
        # A job by its name (`schedule/trend-watch/101/2` is trend-watch), every ghost's run as `ghost`.
        counted = Counter((e["business"], e["via"], e["act"], _job(e["run"]), e["result"]) for e in lines if e["at"] >= since)
        return [{**dict(zip(("business", "via", "act", "job", "result"), key)), "count": n} for key, n in sorted(counted.items(), key=lambda i: (-i[1], i[0]))]

    def started(self) -> None:
        """The mode and what the record holds, in the log."""
        self.log(event="outward_yes", mode=self.mode, days=SUMMARY_DAYS, would_refuse=self.totals())

    def _lines(self) -> list:
        if not self.path or not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, encoding="ascii", errors="replace") as handle:
            for raw in handle:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue          # a line torn by a crash
                if isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in _KEYS):
                    out.append(entry)
        return out

    def _rewrite(self, lines: list) -> None:
        temporary = self.path + ".new"
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="ascii") as handle:
            handle.writelines(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n" for e in lines)
        os.replace(temporary, self.path)


def by_of(run: str) -> str:
    """Whose action it is, for the founders' list: `schedule:<job>`, `mail`
    for the mail keeper, or `ghost` for a ghost's run."""
    parts = str(run).split("/")
    if parts[0] == "schedule" and len(parts) > 1 and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", parts[1]):
        return f"schedule:{parts[1]}"
    return "mail" if run == "mail-keeper" else "ghost"


def _job(run: str) -> str:
    parts = run.split("/")
    return parts[1] if parts[0] == "schedule" and len(parts) > 1 else parts[0]
